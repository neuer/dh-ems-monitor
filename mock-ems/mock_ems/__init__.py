"""Protocol-faithful Mock EMS used by development and acceptance tests."""

from mock_ems.topology import MockConfig, Topology, build_topology

__all__ = ["MockConfig", "Topology", "build_topology"]
