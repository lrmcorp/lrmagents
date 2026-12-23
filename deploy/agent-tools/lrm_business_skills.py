"""Business and marketing skills (wondelai/skills, in /app/skills) are listed only for Lorium and the CMO agent,
so other agents' prompts stay small. The agent sees each skill's name and description and reads SKILL.md and
references/ only when the topic comes up.

Who gets them: agent ids in LRMAGENT_BUSINESS_SKILL_AGENTS (default "default,lrmcmo": Lorium and the CMO), plus any agent whose id or
name contains a word in LRMAGENT_BUSINESS_SKILL_MATCH (default "cmo,marketing")."""
import os
import re

SKILLS = frozenset("""hundred-million-offers one-page-marketing storybrand-messaging contagious made-to-stick
influence-psychology predictable-revenue scorecard-marketing cro-methodology obviously-awesome blue-ocean-strategy
crossing-the-chasm jobs-to-be-done mom-test negotiation lean-startup traction-eos good-strategy-bad-strategy
monetizing-innovation lean-analytics high-output-management drive-motivation grow-business improve-business
create-business cold-start-problem conversion-optimization improve-retention grow-website""".split())


def _list(name, default):
    return [a.strip().lower() for a in os.environ.get(name, default).split(",") if a.strip()]


def _name_of(agent_id):
    try:
        from agent.registry import get_agent_registry
        return str(getattr(get_agent_registry().get(agent_id, require_enabled=False), "name", "") or "")
    except Exception:
        return ""


def gets_skills(agent_id, name=None):
    agent_id = agent_id or "default"
    if agent_id.lower() in _list("LRMAGENT_BUSINESS_SKILL_AGENTS", "default,lrmcmo"):
        return True
    words = set(re.split(r"[^a-z0-9]+", f"{agent_id} {name if name is not None else _name_of(agent_id)}".lower()))
    return any(w in words for w in _list("LRMAGENT_BUSINESS_SKILL_MATCH", "cmo,marketing"))


def hidden_for(agent_id, name=None):
    """Skill names this agent does not see. No agent id is the default agent (Lorium)."""
    return frozenset() if gets_skills(agent_id, name) else SKILLS
