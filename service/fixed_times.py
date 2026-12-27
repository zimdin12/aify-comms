"""How long the service waits before it treats something as gone.

A leaf module: `env_status.py`, `api_core/`, the routers and the reconcilers all read these.
"""

#: An environment whose host has not beaten for this long is offline. Hosts beat every 30 s.
ENVIRONMENT_OFFLINE_SECONDS = 90
#: An operator-started session counts as live for this long after its last beat.
RESIDENT_LEASE_SECONDS = 150
#: How long a status word is used before it is worked out again.
AGENT_LIVENESS_SECONDS = 90
#: A run that no bridge owns has failed after this.
UNOWNED_RUN_STALE_SECONDS = 30 * 60
#: A claimed managed turn whose bridge vanished has failed after this.
MANAGED_RUN_STALE_SECONDS = 5 * 60
#: A turn or a spawn with no progress has failed after this, even while its bridge is alive.
NO_PROGRESS_CEILING_SECONDS = 30 * 60
#: A message that no live agent can take or answer has failed after this.
QUEUED_RUN_BACKSTOP_SECONDS = 180
