"""A Google ADK single-agent loop with bounded tools and a separate workflow gate."""
from __future__ import annotations

import asyncio
from pathlib import Path
from .core import AuditCase
from .tools import EvidenceTools
from .connection import describe_api_error, http_options

PROMPT_PATH = Path(__file__).with_name("instruction.txt")


def build_agent(case: AuditCase, model: str, api_key: str, llm=None):
    """Dependency injection via llm makes tool orchestration testable without an API key."""
    from google import genai
    from google.genai import types
    from google.adk.agents import LlmAgent
    from google.adk.models.google_llm import Gemini

    tools = EvidenceTools(case)
    client = None
    if llm is None:
        client = genai.Client(api_key=api_key.strip(), http_options=http_options())
        llm = Gemini(model=model, client=client)
    agent = LlmAgent(
        name="audit_evidence_assistant",
        description="Ordnet Evidenzen einem ITGC-Objective zu und bereitet ein menschliches Review vor.",
        model=llm,
        instruction=(Path(__file__).with_name("instruction_flexible.txt") if getattr(case, "flexible", False) else PROMPT_PATH).read_text(encoding="utf-8"),
        tools=tools.functions(),
        generate_content_config=types.GenerateContentConfig(temperature=0, max_output_tokens=5000),
    )
    return agent, tools, client


async def run_adk(case: AuditCase, model: str, api_key: str, llm=None, timeout: float = 240):
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from google.adk.agents.run_config import RunConfig
    from google.genai import types

    if llm is None and not api_key.strip():
        raise ValueError("Für den KI-Modus fehlt der Gemini-API-Schlüssel.")
    if not model.strip():
        raise ValueError("Bitte eine verfügbare Modell-ID angeben.")
    case.mode, case.model = "google_adk", model.strip()
    case.log("KI-Zuordnung starten", "start", "adk", {"model": model})
    agent, toolset, client = build_agent(case, model, api_key, llm)
    sessions = InMemorySessionService()
    session = await sessions.create_session(app_name="audit_evidence", user_id="demo_user", session_id=case.run_id)
    runner = Runner(app_name="audit_evidence", agent=agent, session_service=sessions)

    async def consume():
        async for event in runner.run_async(
            user_id="demo_user", session_id=session.id,
            new_message=types.Content(role="user", parts=[types.Part(text="Bearbeite die bestätigte Kontrolle. Nutze die Werkzeuge, prüfe die Nachweise je Stichprobe und alle Dateien und liefere ein kurzes Review-Briefing.")]),
            run_config=RunConfig(max_llm_calls=30),
        ):
            # Do not expose model reasoning/thought parts or API secrets in exports.
            if getattr(event, "usage_metadata", None):
                usage = event.usage_metadata
                case.log("Modellnutzung", "complete", "adk", {
                    "prompt_tokens": getattr(usage, "prompt_token_count", None),
                    "response_tokens": getattr(usage, "candidates_token_count", None),
                })
            if event.is_final_response() and event.content:
                case.narrative = "\n".join(p.text for p in event.content.parts or [] if p.text and not p.thought)

    try:
        await asyncio.wait_for(consume(), timeout=timeout)
        missing = {d for d, doc in case.documents.items() if doc.segments} - {m["document_id"] for m in case.mappings}
        if not case.narrative or missing or not toolset.check_called:
            case.agent_error = (f"Agentenlauf unvollständig: {len(missing)} Dateien ohne Zuordnung; "
                                f"Prüfwerkzeug aufgerufen: {toolset.check_called}; Abschluss vorhanden: {bool(case.narrative)}.")
        else:
            case.agent_completed = True
        case.log("KI-Zuordnung beenden", "complete", "adk", {"completed": case.agent_completed, "error": case.agent_error})
    except Exception as exc:
        # Provider errors can include request details. Export only a safe classification.
        case.agent_error = "KI-Lauf abgebrochen: " + describe_api_error(exc)
        case.log("KI-Zuordnung abgebrochen", "complete", "adk", {"error": case.agent_error})
    finally:
        await runner.close()
        if client is not None:
            await client.aio.aclose()
            client.close()
        case.finish()
    return case


def run_offline(case: AuditCase) -> AuditCase:
    case.mode = "offline"
    case.precheck()
    case.draft_request()
    case.narrative = "Regelbasierte Vorprüfung ohne Sprachmodell. Semantische Evidenzzuordnungen sind in diesem Modus manuell vorzunehmen."
    case.finish()
    return case
