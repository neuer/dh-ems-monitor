"""A Redis double that executes the EMS session hash scripts (issue #61).

The store's atomicity guarantee lives in Lua, so a fake that only records
commands would test nothing. This one models the hash and reproduces each
script's branching, including the generation guard.
"""

from __future__ import annotations

from typing import Any


def execute_session_script(
    hashes: dict[str, dict[str, str]],
    expires: dict[str, int],
    script: str,
    key: str,
    args: tuple[Any, ...],
) -> int:
    if key.startswith("dcm:leader:"):
        # The leader lease shares the eval entry point; a single-instance
        # test always wins it (issue #68).
        return 1
    fields = hashes.setdefault(key, {})
    generation = int(fields.get("generation", "0"))
    if "'token', ARGV[1]" in script:
        token, ttl_s = str(args[0]), int(args[1])
        generation += 1
        fields.clear()
        fields.update({"token": token, "generation": str(generation)})
        expires[key] = ttl_s
        return generation
    if "local healthy" in script:
        owned, ttl_s = int(args[0]), int(args[1])
        if generation > owned:
            return 0
        healthy = fields.get("last_healthy_at")
        fields.clear()
        fields["generation"] = str(generation)
        if healthy is not None:
            fields["last_healthy_at"] = healthy
        expires[key] = ttl_s
        return 1
    if "connected_since" in script:
        moment, owned, ttl_s = (
            str(args[0]),
            int(args[1]),
            int(args[2]),
        )
        if generation != owned:
            return 0
        if "connected_since" not in fields:
            fields["connected_since"] = moment
            fields["streak"] = "1"
        else:
            fields["streak"] = str(int(fields["streak"]) + 1)
        fields["last_healthy_at"] = moment
        expires[key] = ttl_s
        return 1
    raise AssertionError("unexpected Redis script")


class FakeSessionRedis:
    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}
        self.values: dict[str, str] = {}
        self.expires: dict[str, int] = {}
        self.fail_next_eval = False
        self.eval_calls = 0

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            removed += int(
                self.hashes.pop(key, None) is not None
                or self.values.pop(key, None) is not None
            )
            self.expires.pop(key, None)
        return removed

    async def eval(
        self,
        script: str,
        _numkeys: int,
        key: str,
        *args: Any,
    ) -> int:
        self.eval_calls += 1
        if self.fail_next_eval:
            self.fail_next_eval = False
            raise ConnectionError("redis is down")
        return execute_session_script(
            self.hashes,
            self.expires,
            script,
            key,
            args,
        )
