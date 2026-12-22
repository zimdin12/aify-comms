"""How often the service turned something away since it started, for the doctor and the dashboard's agent view."""
from service.api_core.refusal_counts import refusals
from service.api_core.routing import domain_router

router = domain_router()


@router.get("/refusals")
async def get_refusals(agentId: str = ""):
    """Every path with its count, 0 included. With `agentId`, that agent's counts on the paths that can name an agent."""
    return refusals.report(agentId.strip())
