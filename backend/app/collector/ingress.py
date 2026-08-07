from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import socket
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from ipaddress import ip_address, ip_network
from time import monotonic
from typing import Any
from urllib.parse import quote, urlsplit

from sqlalchemy import text

from app.collector.token_store import SESSION_KEY, decode_snapshot
from app.schemas.ems_alarm import parse_alarm_payload

LOGGER = logging.getLogger(__name__)
MAX_FUTURE_SKEW_S = 300

_SIGNATURE_HEADER = "x-dcm-signature"
_SIGNATURE_TIMESTAMP_HEADER = "x-dcm-timestamp"
_SIGNATURE_NONCE_HEADER = "x-dcm-nonce"
_SIGNATURE_MAX_SKEW_S = 300

# Merged alarm observations stay bounded; beyond this the daily full compare
# is the backstop rather than an ever-growing in-memory set (issue #66).
_MAX_MERGED_RESOURCE_IDS = 4096

# Structural bounds (issue #65). The 4 MiB body limit only bounds bytes; a
# legal-sized body can still carry a very large number of small objects, and
# every one of them costs parsing, normalisation, hashing, drift detection and
# a pair of Redis EVAL arguments.
MAX_DEVICES_PER_PAGE = 500
MAX_POINTS_PER_DEVICE = 500
MAX_POINTS_PER_PAGE = 20_000
MAX_ALARMS_PER_BATCH = 500
MAX_IDENTIFIER_LENGTH = 256
MAX_TEXT_LENGTH = 4_096
MAX_JSON_DEPTH = 32


ACK: dict[str, Any] = {
    "error_code": 0,
    "error_msg": "ok",
    "data": {"status": True},
}

_ENQUEUE_BATCH = """
local candidates = {}
local seen_keys = {}
for key_index = 2, #KEYS do
  local dedup_key = KEYS[key_index]
  if not seen_keys[dedup_key] then
    seen_keys[dedup_key] = true
    if redis.call('EXISTS', dedup_key) == 0 then
      table.insert(candidates, key_index)
    end
  end
end
local pending = redis.call('XLEN', KEYS[1])
local max_pending = tonumber(ARGV[3])
if pending + #candidates > max_pending then
  return {-1}
end
local added = {}
for _, key_index in ipairs(candidates) do
  local argument_index = 4 + ((key_index - 2) * 2)
    redis.call(
      'XADD',
      KEYS[1],
      '*',
      'kind',
      ARGV[1],
      'idempotency_key',
      ARGV[argument_index],
      'payload',
      ARGV[argument_index + 1]
    )
    redis.call(
      'SET',
      KEYS[key_index],
      '1',
      'EX',
      tonumber(ARGV[2])
    )
    table.insert(added, key_index - 1)
end
return added
"""


@dataclass(frozen=True, slots=True)
class IngressPolicy:
    expected_version: str
    allowed_sources: tuple[str, ...]
    trusted_proxies: tuple[str, ...] = ()
    # Long-lived push credential, independent of the EMS login session so it
    # survives reconnects instead of leaving the ingress on IP alone (#55).
    push_hmac_secret: str = ""
    # Bounded window after the last healthy session during which a push may
    # still be accepted without a session token. Zero fails closed at once.
    push_grace_s: int = 300


@dataclass(frozen=True, slots=True)
class PushObservation:
    """Per-request timings the handler measured outside the ingress.

    Folded into the status hash the ACK path already writes, so observability
    costs no extra Redis round trip (issue #56).
    """

    body_bytes: int
    read_ms: int
    parse_ms: int
    started: float

    def ack_ms(self) -> int:
        return max(0, round((monotonic() - self.started) * 1000))


@dataclass(frozen=True, slots=True)
class KnownResources:
    spaces: frozenset[str]
    devices: frozenset[str]
    points: frozenset[str]

    @property
    def all(self) -> frozenset[str]:
        return self.spaces | self.devices | self.points


@dataclass(frozen=True, slots=True)
class _DataDriftObservation:
    period: int
    page_no: int
    page_size: int
    devices: frozenset[str]
    points: frozenset[str]


@dataclass(frozen=True, slots=True)
class _AlarmDriftObservation:
    resource_ids: tuple[str, ...]


_DriftObservation = _DataDriftObservation | _AlarmDriftObservation


PolicyProvider = Callable[[], Awaitable[IngressPolicy]]
HostResolver = Callable[[str], Awaitable[tuple[str, ...]]]
SelfMonitor = Callable[[int | None, str, int], Awaitable[None]]
KnownResourceProvider = Callable[[], Awaitable[KnownResources]]


class IngressRejection(ValueError):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class DatabaseIngressPolicyProvider:
    def __init__(
        self,
        *,
        database: Any,
        env: str,
        cache_ttl_s: float = 30,
        max_stale_s: float = 300,
        clock: Callable[[], float] = monotonic,
        resolver: HostResolver | None = None,
        self_monitor: SelfMonitor | None = None,
        cipher: Any | None = None,
    ) -> None:
        if cache_ttl_s <= 0:
            raise ValueError("cache_ttl_s must be positive")
        if max_stale_s < cache_ttl_s:
            raise ValueError("max_stale_s must not be below cache_ttl_s")
        self._database = database
        self._env = env
        self._cipher = cipher
        self._cache_ttl_s = cache_ttl_s
        self._max_stale_s = max_stale_s
        self._clock = clock
        self._resolver = resolver or _resolve_host_addresses
        self._self_monitor = self_monitor
        self._cached: IngressPolicy | None = None
        self._last_success_at = 0.0
        self._refresh_failures = 0
        self._lock = asyncio.Lock()
        self._refresh_task: asyncio.Task[None] | None = None
        self._empty_allowlist_alerted = False
        self._stale_alerted = False

    @property
    def status(self) -> dict[str, Any]:
        """Health surface for operators; deliberately free of CIDR detail."""
        loaded = self._cached is not None
        return {
            "loaded": loaded,
            "age_s": (
                round(self._clock() - self._last_success_at, 3)
                if loaded
                else None
            ),
            "max_stale_s": self._max_stale_s,
            "refresh_failures": self._refresh_failures,
            "fail_closed": loaded and self._is_too_stale(),
        }

    def _is_too_stale(self) -> bool:
        if self._env == "dev":
            return False
        return (
            self._clock() - self._last_success_at > self._max_stale_s
        )

    def invalidate(self) -> None:
        """Force the next call to reload, instead of waiting out the TTL."""
        self._cached = None

    async def __call__(self) -> IngressPolicy:
        now = self._clock()
        cached = self._cached
        if cached is not None:
            if (
                now - self._last_success_at >= self._cache_ttl_s
                and self._refresh_task is None
            ):
                task = asyncio.create_task(
                    self._refresh(),
                    name="ems-ingress-policy-refresh",
                )
                self._refresh_task = task
                task.add_done_callback(self._refresh_finished)
            # Serving a cached policy forever means a revoked source CIDR or a
            # tightened proxy rule never takes effect while the database is
            # down. Past max_stale the authorization decision is not
            # trustworthy any more (issue #60).
            if self._is_too_stale():
                await self._alert_stale()
                raise IngressRejection(
                    1,
                    "authorization policy is stale",
                )
            return cached
        async with self._lock:
            cached = self._cached
            if cached is not None:
                return cached
            policy = await self._load()
            self._record_success(policy)
            return policy

    async def aclose(self) -> None:
        task = self._refresh_task
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def _record_success(self, policy: IngressPolicy) -> None:
        self._cached = policy
        self._last_success_at = self._clock()
        self._refresh_failures = 0
        self._stale_alerted = False

    async def _alert_stale(self) -> None:
        if self._stale_alerted or self._self_monitor is None:
            return
        self._stale_alerted = True
        try:
            await self._self_monitor(
                None,
                "EMS ingress authorization policy exceeded max stale age",
                1,
            )
        except Exception as exc:
            LOGGER.warning(
                "EMS ingress stale policy alert failed: %s",
                type(exc).__name__,
            )

    async def _refresh(self) -> None:
        try:
            async with self._lock:
                policy = await self._load()
                self._record_success(policy)
        except Exception as exc:
            self._refresh_failures += 1
            LOGGER.warning(
                "EMS ingress policy refresh failed: %s attempts=%d",
                type(exc).__name__,
                self._refresh_failures,
            )

    def _refresh_finished(
        self,
        task: asyncio.Task[None],
    ) -> None:
        if self._refresh_task is task:
            self._refresh_task = None

    async def _load(self) -> IngressPolicy:
        async with self._database.session() as session:
            result = await session.execute(
                text("SELECT value FROM app_settings WHERE key = 'ems'")
            )
            stored = result.scalar_one_or_none()
            if self._env == "dev" and isinstance(stored, Mapping):
                base_url = stored.get("base_url")
                hostname = (
                    urlsplit(base_url).hostname if isinstance(base_url, str) else None
                )
                if not hostname:
                    raise ValueError("EMS ingress base_url is invalid")
                resolved_sources = list(await self._resolver(hostname))
                stored_sources = stored.get(
                    "allowed_sources",
                    (),
                )
                stored = {
                    **stored,
                    "allowed_sources": resolved_sources,
                }
                if (
                    not isinstance(stored_sources, (list, tuple))
                    or list(stored_sources) != resolved_sources
                ):
                    await session.execute(
                        text(
                            "UPDATE app_settings "
                            "SET value = jsonb_set("
                            "value, '{allowed_sources}', "
                            "CAST(:sources AS jsonb), true"
                            "), updated_at = now() "
                            "WHERE key = 'ems'"
                        ),
                        {"sources": json.dumps(resolved_sources)},
                    )
                    await session.commit()
        policy = _parse_policy(stored, self._cipher)
        if (
            self._env != "dev"
            and not policy.allowed_sources
            and self._self_monitor is not None
            and not self._empty_allowlist_alerted
        ):
            await self._self_monitor(
                None,
                "EMS ingress allowed_sources is empty",
                1,
            )
            self._empty_allowlist_alerted = True
        elif policy.allowed_sources:
            self._empty_allowlist_alerted = False
        return policy


class DatabaseKnownResourceProvider:
    def __init__(
        self,
        *,
        database: Any,
        cache_ttl_s: float = 30,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if cache_ttl_s <= 0:
            raise ValueError("cache_ttl_s must be positive")
        self._database = database
        self._cache_ttl_s = cache_ttl_s
        self._clock = clock
        self._cached: KnownResources | None = None
        self._cached_at = 0.0
        self._lock = asyncio.Lock()

    async def __call__(self) -> KnownResources:
        now = self._clock()
        cached = self._cached
        if cached is not None and now - self._cached_at < self._cache_ttl_s:
            return cached
        async with self._lock:
            now = self._clock()
            cached = self._cached
            if cached is not None and now - self._cached_at < self._cache_ttl_s:
                return cached
            async with self._database.session() as session:
                result = await session.execute(
                    text(
                        "SELECT resource_id, 'space' AS resource_kind "
                        "FROM spaces WHERE NOT is_deleted "
                        "UNION ALL "
                        "SELECT resource_id, 'device' AS resource_kind "
                        "FROM devices WHERE NOT is_deleted "
                        "UNION ALL "
                        "SELECT resource_id, 'point' AS resource_kind "
                        "FROM points WHERE NOT is_deleted"
                    )
                )
                rows = result.all()
            groups: dict[str, set[str]] = {
                "space": set(),
                "device": set(),
                "point": set(),
            }
            for resource_id, resource_kind in rows:
                if not isinstance(resource_id, str) or resource_kind not in groups:
                    raise ValueError("invalid known resource row")
                groups[resource_kind].add(resource_id)
            resources = KnownResources(
                spaces=frozenset(groups["space"]),
                devices=frozenset(groups["device"]),
                points=frozenset(groups["point"]),
            )
            self._cached = resources
            self._cached_at = now
            return resources


class EmsPushIngress:
    def __init__(
        self,
        *,
        redis: Any,
        policy_provider: PolicyProvider,
        drift_monitor: Any | None = None,
        known_resources: KnownResourceProvider | None = None,
        self_monitor: SelfMonitor | None = None,
        max_pending_periods: int = 4,
        max_drift_queue: int = 32,
        wall_clock: Callable[[], datetime] = (lambda: datetime.now(UTC)),
    ) -> None:
        if max_pending_periods <= 0:
            raise ValueError("max_pending_periods must be positive")
        if max_drift_queue <= 0:
            raise ValueError("max_drift_queue must be positive")
        self._redis = redis
        self._policy_provider = policy_provider
        self._drift_monitor = drift_monitor
        self._known_resources = known_resources
        self._self_monitor = self_monitor
        self._degraded_alerted = False
        self._period_pages: dict[
            int,
            tuple[int, dict[int, set[str]]],
        ] = {}
        self._period_lock = asyncio.Lock()
        self._max_pending_periods = max_pending_periods
        self._wall_clock = wall_clock
        # Keyed rather than a plain queue so repeated sightings of the same
        # resource collapse instead of consuming capacity (issue #66).
        self._pending_drift: dict[tuple[Any, ...], _DriftObservation] = {}
        self._max_drift_queue = max_drift_queue
        self._drift_dropped = 0
        self._drift_alerted = False
        self._drift_available = asyncio.Event()
        self._drift_alert_tasks: set[asyncio.Task[None]] = set()
        self._drift_worker: asyncio.Task[None] | None = None

    @property
    def pending_drift_observations(self) -> int:
        return len(self._pending_drift)

    @property
    def dropped_drift_observations(self) -> int:
        """Observations refused because the coalesced map was still full."""
        return self._drift_dropped

    async def receive_data(
        self,
        payload: object,
        *,
        peer_ip: str,
        token: str | None,
        forwarded_for: str | None = None,
        authorized_policy: IngressPolicy | None = None,
        observed: PushObservation | None = None,
    ) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise ValueError("invalid EMS data push")
        policy = authorized_policy or await self.authorize(
            peer_ip=peer_ip,
            token=token,
            forwarded_for=forwarded_for,
        )
        received_at = self._wall_clock()
        normalized = _normalize_data_push(
            payload,
            expected_version=policy.expected_version,
            now=received_at,
        )
        data = normalized["data"]
        idempotency_key = f"{data['period']}:{data['page_no']}"
        added = await self._enqueue_batch(
            stream="dcm:ingress:data",
            kind="data",
            ttl_s=172_800,
            max_pending_items=32,
            items=(
                (
                    f"dcm:ingress:data:dedup:{idempotency_key}",
                    idempotency_key,
                    json.dumps(
                        normalized,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                ),
            ),
        )
        if (
            added
            and self._drift_monitor is not None
            and self._known_resources is not None
        ):
            self._schedule_drift(_data_drift_observation(normalized))
        await self._redis.hset(
            "dcm:collector:data-push",
            mapping={
                "last_at": received_at.astimezone(UTC).isoformat(),
                "period": data["period"],
                "pages": data["page_size"],
                **_observation_fields(observed),
            },
        )
        return ACK

    async def receive_alarm(
        self,
        payload: object,
        *,
        peer_ip: str,
        token: str | None,
        forwarded_for: str | None = None,
        authorized_policy: IngressPolicy | None = None,
        observed: PushObservation | None = None,
    ) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise ValueError("invalid EMS alarm push")
        policy = authorized_policy or await self.authorize(
            peer_ip=peer_ip,
            token=token,
            forwarded_for=forwarded_for,
        )
        received_at = self._wall_clock()
        # Kind resolution must not delay ACK: only use a warm cache hit.
        known: KnownResources | None = None
        provider = self._known_resources
        if provider is not None:
            cached = getattr(provider, "_cached", None)
            if isinstance(cached, KnownResources):
                known = cached
        items = _normalize_alarm_push(
            payload,
            expected_version=policy.expected_version,
            now=received_at,
            known=known,
        )
        queue_items = tuple(
            (
                f"dcm:ingress:alarm:dedup:{_alarm_idempotency_key(item)}",
                _alarm_idempotency_key(item),
                json.dumps(
                    item,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            )
            for item in items
        )
        added = await self._enqueue_batch(
            stream="dcm:ingress:alarm",
            kind="alarm",
            ttl_s=7_776_000,
            max_pending_items=1_024,
            items=queue_items,
        )
        if (
            added
            and self._drift_monitor is not None
            and self._known_resources is not None
        ):
            self._schedule_drift(
                _AlarmDriftObservation(
                    resource_ids=tuple(
                        items[item_index - 1]["resource_id"] for item_index in added
                    )
                )
            )
        await self._redis.hset(
            "dcm:collector:alarm-push",
            mapping={
                "last_at": received_at.astimezone(UTC).isoformat(),
                "items": len(items),
                **_observation_fields(observed),
            },
        )
        return ACK

    async def authorize(
        self,
        *,
        peer_ip: str,
        token: str | None,
        forwarded_for: str | None = None,
    ) -> IngressPolicy:
        policy = await self._policy_provider()
        source_ip = _source_ip(
            peer_ip,
            forwarded_for,
            policy.trusted_proxies,
        )
        _require_allowed_source(source_ip, policy.allowed_sources)
        await self._require_token(token, policy)
        return policy

    async def record_timeout(self, stage: str) -> None:
        """Count which stage ran out of budget; never fail the ACK path."""
        try:
            await self._redis.hincrby(
                "dcm:collector:push-timeouts",
                stage,
                1,
            )
        except Exception as exc:
            LOGGER.warning(
                "EMS ingress timeout counter unavailable: %s",
                type(exc).__name__,
            )

    async def aclose(self) -> None:
        alerts = tuple(self._drift_alert_tasks)
        if alerts:
            await asyncio.gather(*alerts, return_exceptions=True)
        worker = self._drift_worker
        if worker is not None:
            worker.cancel()
            await asyncio.gather(
                worker,
                return_exceptions=True,
            )
        close_policy = getattr(
            self._policy_provider,
            "aclose",
            None,
        )
        if close_policy is not None:
            await close_policy()

    def _schedule_drift(
        self,
        observation: _DriftObservation,
    ) -> None:
        """Coalesce by resource before it can ever come to dropping.

        Issue #66: the queue held one entry per push, so a burst of unknown
        resources filled it and the oldest observations -- the first sighting
        of a new device, exactly the interesting one -- were discarded with
        only a log line.
        """
        key = _drift_key(observation)
        existing = self._pending_drift.get(key)
        if existing is not None:
            self._pending_drift[key] = _merge_drift(existing, observation)
            return
        if len(self._pending_drift) >= self._max_drift_queue:
            self._drift_dropped += 1
            self._schedule_drift_alert()
            return
        self._pending_drift[key] = observation
        self._drift_available.set()
        if self._drift_worker is None or self._drift_worker.done():
            self._drift_worker = asyncio.create_task(
                self._run_drift_worker(),
                name="ems-ingress-drift",
            )

    def _schedule_drift_alert(self) -> None:
        if self._self_monitor is None or self._drift_alerted:
            return
        self._drift_alerted = True
        task = asyncio.create_task(
            self._emit_drift_alert(),
            name="ems-ingress-drift-alert",
        )
        self._drift_alert_tasks.add(task)
        task.add_done_callback(self._drift_alert_tasks.discard)

    async def _emit_drift_alert(self) -> None:
        if self._self_monitor is None:
            return
        try:
            await self._self_monitor(
                None,
                "EMS ingress drift observation queue is saturated",
                1,
            )
        except Exception as exc:
            LOGGER.warning(
                "EMS ingress drift alert failed: %s",
                type(exc).__name__,
            )

    async def _run_drift_worker(self) -> None:
        while True:
            if not self._pending_drift:
                self._drift_available.clear()
                await self._drift_available.wait()
                continue
            _key, observation = self._pending_drift.popitem()
            if not self._pending_drift:
                # Back below the high-water mark, so re-arm the alert edge.
                self._drift_alerted = False
            try:
                if isinstance(
                    observation,
                    _DataDriftObservation,
                ):
                    await self._observe_data_resources(observation)
                else:
                    await self._observe_alarm_resources(observation)
            except Exception as exc:
                LOGGER.warning(
                    "EMS ingress drift observation failed: %s",
                    type(exc).__name__,
                )

    async def _enqueue_batch(
        self,
        *,
        stream: str,
        kind: str,
        ttl_s: int,
        max_pending_items: int,
        items: tuple[tuple[str, str, str], ...],
    ) -> tuple[int, ...]:
        if not items:
            return ()
        if len(items) > MAX_ALARMS_PER_BATCH:
            # One EVAL must stay bounded in both argument count and work;
            # beyond this EMS is expected to paginate (issue #65).
            raise IngressRejection(1, "batch too large")
        keys = [stream, *(item[0] for item in items)]
        arguments = [
            kind,
            str(ttl_s),
            str(max_pending_items),
            *(
                value
                for _, idempotency_key, payload in items
                for value in (idempotency_key, payload)
            ),
        ]
        try:
            result = await self._redis.eval(
                _ENQUEUE_BATCH,
                len(keys),
                *keys,
                *arguments,
            )
        except Exception as exc:
            LOGGER.warning(
                "EMS ingress queue unavailable: %s",
                type(exc).__name__,
            )
            raise IngressRejection(
                1,
                "queue unavailable",
            ) from exc
        added = tuple(int(value) for value in result)
        if -1 in added:
            raise IngressRejection(1, "queue saturated")
        return added

    async def _require_token(
        self,
        token: str | None,
        policy: IngressPolicy,
    ) -> None:
        try:
            session = decode_snapshot(
                await self._redis.hgetall(SESSION_KEY)
            )
            active = session.token
        except Exception as exc:
            LOGGER.warning(
                "EMS ingress token store unavailable: %s",
                type(exc).__name__,
            )
            raise IngressRejection(
                1,
                "receiver unavailable",
            ) from exc
        # When a live EMS session token exists, push must present it (#12).
        if isinstance(active, str) and active:
            if token is None or not hmac.compare_digest(active, token):
                raise IngressRejection(2, "token invalid")
            return
        if policy.push_hmac_secret:
            # The request signature is the standing credential; it does not
            # depend on a session, so no grace window is needed.
            return
        await self._require_grace(policy)

    async def _require_grace(self, policy: IngressPolicy) -> None:
        """Bound the IP-only window that a dropped session opens (issue #55).

        Issue #36 skipped the token comparison whenever no session token
        existed, so a collector restart or a cleared Redis downgraded push
        authentication to source IP indefinitely.
        """
        if policy.push_grace_s <= 0:
            raise IngressRejection(2, "token required")
        try:
            last_healthy = decode_snapshot(
                await self._redis.hgetall(SESSION_KEY)
            ).last_healthy_at
        except Exception as exc:
            raise IngressRejection(1, "receiver unavailable") from exc
        if last_healthy is None:
            # No session has ever been healthy, so there is nothing to grant a
            # grace period against.
            raise IngressRejection(2, "token required")
        age_s = max(
            0.0,
            (
                self._wall_clock().astimezone(UTC) - last_healthy
            ).total_seconds(),
        )
        if age_s > policy.push_grace_s:
            await self._alert_degraded(
                "EMS ingress push grace window expired",
                recovered=False,
            )
            raise IngressRejection(2, "token required")
        await self._alert_degraded(
            "EMS ingress accepted push without a session token",
            recovered=False,
        )

    async def _alert_degraded(
        self,
        reason: str,
        *,
        recovered: bool,
    ) -> None:
        if self._self_monitor is None or self._degraded_alerted == (
            not recovered
        ):
            return
        self._degraded_alerted = not recovered
        try:
            await self._self_monitor(None, reason, 1)
        except Exception as exc:
            LOGGER.warning(
                "EMS ingress degradation alert failed: %s",
                type(exc).__name__,
            )

    async def verify_signature(
        self,
        *,
        policy: IngressPolicy,
        method: str,
        path: str,
        body: bytes,
        headers: Mapping[str, str],
    ) -> None:
        """Check the standing push signature; a no-op when none is configured."""
        if not policy.push_hmac_secret:
            return
        timestamp = headers.get(_SIGNATURE_TIMESTAMP_HEADER)
        nonce = headers.get(_SIGNATURE_NONCE_HEADER)
        provided = headers.get(_SIGNATURE_HEADER)
        if (
            not timestamp
            or not nonce
            or not provided
            or len(nonce) > 128
            or len(provided) > 256
        ):
            raise IngressRejection(2, "signature required")
        try:
            issued_at = int(timestamp)
        except ValueError as exc:
            raise IngressRejection(2, "signature invalid") from exc
        now = int(self._wall_clock().astimezone(UTC).timestamp())
        if abs(now - issued_at) > _SIGNATURE_MAX_SKEW_S:
            raise IngressRejection(2, "signature expired")
        expected = hmac.new(
            policy.push_hmac_secret.encode("utf-8"),
            "\n".join(
                (
                    timestamp,
                    nonce,
                    method.upper(),
                    path,
                    hashlib.sha256(body).hexdigest(),
                )
            ).encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, provided):
            raise IngressRejection(2, "signature invalid")
        await self._consume_nonce(nonce)

    async def _consume_nonce(self, nonce: str) -> None:
        try:
            first_use = await self._redis.set(
                f"dcm:ingress:nonce:{nonce}",
                "1",
                nx=True,
                ex=_SIGNATURE_MAX_SKEW_S * 2,
            )
        except Exception as exc:
            raise IngressRejection(1, "receiver unavailable") from exc
        if not first_use:
            raise IngressRejection(2, "signature replayed")

    async def _observe_data_resources(
        self,
        observation: _DataDriftObservation,
    ) -> None:
        provider = self._known_resources
        if provider is None:
            return
        known = await provider()
        for device_id in observation.devices:
            if device_id not in known.devices:
                await self._drift_monitor.observe_unknown_resource(device_id)
        for point_id in observation.points:
            if point_id not in known.points:
                await self._drift_monitor.observe_unknown_resource(point_id)
        completed = await self._add_period_page(
            period=observation.period,
            page_no=observation.page_no,
            page_size=observation.page_size,
            devices=set(observation.devices),
        )
        if completed is not None:
            await self._drift_monitor.observe_device_period(
                completed,
                set(known.devices),
            )

    async def _observe_alarm_resources(
        self,
        observation: _AlarmDriftObservation,
    ) -> None:
        provider = self._known_resources
        if provider is None:
            return
        known = await provider()
        for resource_id in observation.resource_ids:
            if resource_id not in known.all:
                await self._drift_monitor.observe_unknown_resource(resource_id)

    async def _add_period_page(
        self,
        *,
        period: int,
        page_no: int,
        page_size: int,
        devices: set[str],
    ) -> set[str] | None:
        async with self._period_lock:
            pending = self._period_pages.get(period)
            if pending is None:
                if len(self._period_pages) >= self._max_pending_periods:
                    oldest = min(self._period_pages)
                    if period < oldest:
                        return None
                    self._period_pages.pop(oldest, None)
                pages: dict[int, set[str]] = {}
                pending = (page_size, pages)
                self._period_pages[period] = pending
            total_pages, pages = pending
            if total_pages != page_size:
                raise ValueError("conflicting EMS page total")
            pages[page_no] = devices
            if len(pages) != total_pages:
                return None
            self._period_pages.pop(period, None)
            return set().union(*pages.values())


def _drift_key(observation: _DriftObservation) -> tuple[Any, ...]:
    if isinstance(observation, _DataDriftObservation):
        # A re-pushed page describes the same devices, so it replaces rather
        # than queues behind the earlier sighting.
        return ("data", observation.period, observation.page_no)
    # Alarm observations carry only resource ids, so they all merge into one
    # accumulating entry.
    return ("alarm",)


def _merge_drift(
    existing: _DriftObservation,
    incoming: _DriftObservation,
) -> _DriftObservation:
    if isinstance(existing, _AlarmDriftObservation) and isinstance(
        incoming,
        _AlarmDriftObservation,
    ):
        merged = dict.fromkeys(
            (*existing.resource_ids, *incoming.resource_ids)
        )
        return _AlarmDriftObservation(
            resource_ids=tuple(merged)[:_MAX_MERGED_RESOURCE_IDS],
        )
    return incoming


def _observation_fields(
    observed: PushObservation | None,
) -> dict[str, int]:
    if observed is None:
        return {}
    return {
        "body_bytes": observed.body_bytes,
        "read_ms": observed.read_ms,
        "parse_ms": observed.parse_ms,
        "ack_ms": observed.ack_ms(),
    }


def _normalize_data_push(
    payload: object,
    *,
    expected_version: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise ValueError("invalid EMS data push")
    if payload.get("version") != expected_version:
        raise ValueError("invalid EMS version")
    data = payload.get("data")
    if not isinstance(data, Mapping):
        raise ValueError("invalid EMS data push")
    period = _positive_integer(data.get("period"), "period")
    current = now or datetime.now(UTC)
    if period > int(current.timestamp()) + MAX_FUTURE_SKEW_S:
        raise ValueError("future EMS period")
    page_no = _positive_integer(data.get("page_no"), "page_no")
    if (
        "page_size" in data
        and "page_num" in data
        and data["page_size"] != data["page_num"]
    ):
        raise ValueError("conflicting EMS page aliases")
    page_size_value = data.get("page_size", data.get("page_num"))
    page_size = _positive_integer(page_size_value, "page_size")
    if page_no > page_size:
        raise ValueError("invalid EMS page_no")
    devices = data.get("devices")
    if not isinstance(devices, list) or not all(
        isinstance(device, Mapping) for device in devices
    ):
        raise ValueError("invalid EMS devices")
    if len(devices) > MAX_DEVICES_PER_PAGE:
        raise ValueError("too many EMS devices in one page")
    normalized_devices = [_normalize_device(device) for device in devices]
    total_points = sum(
        len(device["points"] or ()) for device in normalized_devices
    )
    if total_points > MAX_POINTS_PER_PAGE:
        raise ValueError("too many EMS points in one page")
    if any(
        point["save_time"] > period + MAX_FUTURE_SKEW_S
        for device in normalized_devices
        for point in (device["points"] or ())
    ):
        raise ValueError("future EMS point save_time")
    normalized = dict(payload)
    normalized["data"] = {
        **dict(data),
        "period": period,
        "page_no": page_no,
        "page_size": page_size,
        "devices": normalized_devices,
    }
    normalized["data"].pop("page_num", None)
    return normalized


def _data_drift_observation(
    payload: Mapping[str, Any],
) -> _DataDriftObservation:
    data = payload["data"]
    devices = data["devices"]
    return _DataDriftObservation(
        period=data["period"],
        page_no=data["page_no"],
        page_size=data["page_size"],
        devices=frozenset(device["resource_id"] for device in devices),
        points=frozenset(
            point["resource_id"]
            for device in devices
            for point in (device["points"] or ())
        ),
    )


def _parse_policy(
    stored: object,
    cipher: Any | None = None,
) -> IngressPolicy:
    if not isinstance(stored, Mapping):
        raise ValueError("EMS ingress policy is missing")
    version = stored.get("version")
    if not isinstance(version, str) or not version:
        raise ValueError("EMS ingress version is invalid")
    allowed_sources = _network_values(
        stored.get("allowed_sources", ()),
        "allowed_sources",
    )
    trusted_proxies = _network_values(
        stored.get("trusted_proxies", ()),
        "trusted_proxies",
    )
    return IngressPolicy(
        expected_version=version,
        allowed_sources=allowed_sources,
        trusted_proxies=trusted_proxies,
        push_hmac_secret=_push_hmac_secret(stored, cipher),
        push_grace_s=_push_grace_s(stored),
    )


def _push_hmac_secret(
    stored: Mapping[str, Any],
    cipher: Any | None,
) -> str:
    encrypted = stored.get("push_hmac_secret_enc")
    if encrypted is None:
        return ""
    if (
        not isinstance(encrypted, str)
        or not encrypted
        or cipher is None
    ):
        raise ValueError("EMS ingress push secret is invalid")
    secret = cipher.decrypt(encrypted).get_secret_value()
    if len(secret.encode("utf-8")) < 32:
        raise ValueError("EMS ingress push secret is too short")
    return secret


def _push_grace_s(stored: Mapping[str, Any]) -> int:
    value = stored.get("push_grace_s", 300)
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= 86_400
    ):
        raise ValueError("EMS ingress push_grace_s is invalid")
    return value


async def _resolve_host_addresses(host: str) -> tuple[str, ...]:
    loop = asyncio.get_running_loop()
    records = await loop.getaddrinfo(
        host,
        None,
        type=socket.SOCK_STREAM,
    )
    return tuple(sorted({str(record[4][0]) for record in records}))


def _network_values(
    value: object,
    name: str,
) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not all(
        isinstance(item, str) and item for item in value
    ):
        raise ValueError(f"EMS ingress {name} is invalid")
    values = tuple(value)
    for item in values:
        ip_network(item, strict=False)
    return values


def _normalize_device(device: Mapping[str, Any]) -> dict[str, Any]:
    resource_id = _resource_id(device)
    status = device.get("status")
    if isinstance(status, bool) or not isinstance(status, int) or status not in {0, 1}:
        raise ValueError("invalid EMS device status")
    points = device.get("points")
    if points is not None and (
        not isinstance(points, list)
        or not all(isinstance(point, Mapping) for point in points)
    ):
        raise ValueError("invalid EMS points")
    if points is not None and len(points) > MAX_POINTS_PER_DEVICE:
        raise ValueError("too many EMS points on one device")
    normalized = {
        **dict(device),
        "resource_id": resource_id,
        "status": status,
        "points": (
            None if points is None else [_normalize_point(point) for point in points]
        ),
    }
    normalized.pop("resource_ids", None)
    return normalized


def _normalize_point(point: Mapping[str, Any]) -> dict[str, Any]:
    resource_id = _resource_id(point)
    real_value = point.get("real_value")
    if not isinstance(real_value, str):
        raise ValueError("invalid EMS point real_value")
    save_time = point.get("save_time")
    if isinstance(save_time, bool) or not isinstance(save_time, int) or save_time < 0:
        raise ValueError("invalid EMS point save_time")
    normalized = {
        **dict(point),
        "resource_id": resource_id,
        "real_value": real_value,
        "save_time": save_time,
    }
    normalized.pop("resource_ids", None)
    return normalized


def _normalize_alarm_push(
    payload: object,
    *,
    expected_version: str,
    now: datetime | None = None,
    known: KnownResources | None = None,
) -> list[dict[str, Any]]:
    if not isinstance(payload, Mapping):
        raise ValueError("invalid EMS alarm push")
    if payload.get("version") != expected_version:
        raise ValueError("invalid EMS version")
    data = payload.get("data")
    if not isinstance(data, Mapping):
        raise ValueError("invalid EMS alarm push")
    plural = data.get("alarms")
    singular = data.get("alarm")
    if (
        plural is not None
        and singular is not None
        and plural != singular
    ):
        raise ValueError("conflicting EMS alarm aliases")
    items = plural if plural is not None else singular
    if not isinstance(items, list) or not all(
        isinstance(item, Mapping) for item in items
    ):
        raise ValueError("invalid EMS alarms")
    if len(items) > MAX_ALARMS_PER_BATCH:
        raise ValueError("too many EMS alarms in one batch")
    normalized: list[dict[str, Any]] = []
    for item in items:
        guid = item.get("guid")
        if not isinstance(guid, str) or not guid:
            raise ValueError("invalid EMS alarm guid")
        resource_id = _resource_id(item)
        msg_type = item.get("msg_type")
        if (
            isinstance(msg_type, bool)
            or not isinstance(msg_type, int)
            or msg_type not in {0, 1, 2, 3}
        ):
            raise ValueError("invalid EMS alarm msg_type")
        lifecycle = {
            0: ("event_alarm", "event_time"),
            1: ("event_recover", "recover_time"),
            2: ("event_accept", "accept_time"),
            3: ("event_confirm", "confirm_time"),
        }[msg_type]
        for section_name in (
            "event_alarm",
            "event_recover",
            "event_accept",
            "event_confirm",
        ):
            section = item.get(section_name)
            if section is not None and not isinstance(
                section,
                Mapping,
            ):
                raise ValueError(f"invalid EMS alarm {section_name}")
        section = item.get(lifecycle[0])
        if not isinstance(section, Mapping):
            raise ValueError(f"invalid EMS alarm {lifecycle[0]}")
        if lifecycle[1] not in section:
            raise ValueError(f"invalid EMS alarm {lifecycle[1]}")
        timestamp = _alarm_lifecycle_time(
            section[lifecycle[1]],
            name=lifecycle[1],
            allow_unknown=msg_type in {2, 3},
        )
        current = now or datetime.now(UTC)
        resource_kind = _resolve_resource_kind(
            resource_id,
            known=known,
        )
        normalized_item = {
            **dict(item),
            "guid": guid,
            "resource_id": resource_id,
            "msg_type": msg_type,
            lifecycle[0]: {
                **dict(section),
                lifecycle[1]: timestamp,
            },
            "_raw_payload": dict(item),
            "_ingest_source": "realtime",
            "_resource_kind": resource_kind,
        }
        normalized_item.pop("resource_ids", None)
        parse_alarm_payload(
            normalized_item,
            now=current,
        )
        normalized.append(normalized_item)
    return normalized


def _resolve_resource_kind(
    resource_id: str,
    *,
    known: KnownResources | None = None,
) -> str:
    """Map EMS resource_id to point/device/space when topology is known."""
    if known is None:
        return "point"
    if resource_id in known.points:
        return "point"
    if resource_id in known.devices:
        return "device"
    if resource_id in known.spaces:
        return "space"
    return "point"


def _resource_id(item: Mapping[str, Any]) -> str:
    """Accept either spelling, but refuse a request that uses both differently.

    Issue #65: preferring one alias silently picked a winner, so a payload
    carrying two different resources was accepted as one of them with no way
    to tell which the sender meant.
    """
    singular = item.get("resource_id")
    plural = item.get("resource_ids")
    if isinstance(plural, list) and len(plural) == 1:
        plural = plural[0]
    if (
        singular is not None
        and plural is not None
        and singular != plural
    ):
        raise ValueError("conflicting EMS resource_id aliases")
    value = singular if singular is not None else plural
    if (
        not isinstance(value, str)
        or not value
        or len(value) > MAX_IDENTIFIER_LENGTH
    ):
        raise ValueError("invalid EMS resource_id")
    return value


def _alarm_idempotency_key(item: Mapping[str, Any]) -> str:
    msg_type = item["msg_type"]
    lifecycle = {
        0: ("event_alarm", "event_time"),
        1: ("event_recover", "recover_time"),
        2: ("event_accept", "accept_time"),
        3: ("event_confirm", "confirm_time"),
    }[msg_type]
    section = item[lifecycle[0]]
    timestamp = section[lifecycle[1]]
    if timestamp is None:
        canonical = json.dumps(
            item,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        timestamp_key = f"unknown-{hashlib.sha256(canonical.encode()).hexdigest()}"
    else:
        timestamp_key = str(timestamp)
    guid = quote(item["guid"], safe="")
    return f"{guid}:{msg_type}:{timestamp_key}"


def _alarm_lifecycle_time(
    value: object,
    *,
    name: str,
    allow_unknown: bool,
) -> int | None:
    if allow_unknown and (
        value is None
        or value == ""
        or (not isinstance(value, bool) and value in (0, "0"))
    ):
        return None
    if allow_unknown and isinstance(value, str) and value.isdecimal():
        value = int(value)
    return _positive_integer(value, name)


def _positive_integer(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"invalid EMS {name}")
    return value


def _source_ip(
    peer_ip: str,
    forwarded_for: str | None,
    trusted_proxies: tuple[str, ...],
) -> str:
    peer = ip_address(peer_ip)
    if forwarded_for is None or not _in_networks(
        peer,
        trusted_proxies,
    ):
        return str(peer)
    forwarded = [
        ip_address(value.strip()) for value in forwarded_for.split(",") if value.strip()
    ]
    if not forwarded:
        raise ValueError("invalid forwarded source")
    for candidate in reversed(forwarded):
        if not _in_networks(candidate, trusted_proxies):
            return str(candidate)
    return str(forwarded[0])


def _require_allowed_source(
    source_ip: str,
    allowed_sources: tuple[str, ...],
) -> None:
    if not allowed_sources or not _in_networks(
        ip_address(source_ip),
        allowed_sources,
    ):
        raise ValueError("EMS source is not allowed")


def _in_networks(address: Any, networks: tuple[str, ...]) -> bool:
    return any(address in ip_network(value, strict=False) for value in networks)
