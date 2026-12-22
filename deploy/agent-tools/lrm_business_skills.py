"""Business and marketing skills (wondelai/skills, in /app/skills) are listed only for the agents named in
LRMAGENT_BUSINESS_SKILL_AGENTS (default: Lorium, agent id "default"), so other agents' prompts stay small.
The agent sees each skill's name and description and reads SKILL.md and references/ only when the topic comes up."""
import os

SKILLS = frozenset("""hundred-million-offers one-page-marketing storybrand-messaging contagious made-to-stick
influence-psychology predictable-revenue scorecard-marketing cro-methodology obviously-awesome blue-ocean-strategy
crossing-the-chasm jobs-to-be-done mom-test negotiation lean-startup traction-eos good-strategy-bad-strategy
monetizing-innovation lean-analytics high-output-management drive-motivation grow-business improve-business
create-business cold-start-problem""".split())


def _agents():
    raw = os.environ.get("LRMAGENT_BUSINESS_SKILL_AGENTS", "default")
    return {a.strip() for a in raw.split(",") if a.strip()}


def hidden_for(agent_id):
    """Skill names this agent does not see. No agent id is the default agent (Lorium)."""
    return frozenset() if (agent_id or "default") in _agents() else SKILLS
