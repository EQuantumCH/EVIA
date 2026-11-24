"""Bounded Gemini connection check; never exports keys or provider payloads."""
from __future__ import annotations


def http_options(*, probe: bool = False):
    from google.genai import types
    return types.HttpOptions(
        timeout=20000 if probe else 45000,
        retry_options=types.HttpRetryOptions(
            attempts=2 if probe else 3, initial_delay=2, max_delay=8,
            exp_base=2, jitter=1, http_status_codes=[500, 502, 503, 504],
        ),
    )


def describe_api_error(exc: Exception) -> str:
    # Do not show str(exc): providers can include request data or credentials.
    raw_code = getattr(exc, "code", None)
    code = raw_code if isinstance(raw_code, int) and 100 <= raw_code <= 599 else None
    advice = {
        400: "Anfrage oder Modellparameter prüfen; Projektvoraussetzungen können fehlen.",
        401: "Authentifizierung fehlgeschlagen. API-Schlüssel lokal prüfen.",
        403: "Zugriff verweigert. Projektfreigabe und Berechtigungen prüfen.",
        404: "Modell oder Ressource nicht gefunden. Modell-ID und Projektzugang prüfen.",
        429: "Anfragenlimit oder Kontingent erreicht. Ratenbegrenzung im Projekt prüfen.",
        500: "Interner Fehler der Gemini-API. Später erneut versuchen.",
        502: "Fehler beim API-Gateway. Später erneut versuchen.",
        503: "Gemini meldet UNAVAILABLE: Modell überlastet oder vorübergehend nicht verfügbar. Später oder mit anderer freigegebener Modell-ID testen.",
        504: "Zeitüberschreitung bei der Gemini-API. Später erneut versuchen.",
    }
    prefix = f"{type(exc).__name__}" + (f" · HTTP {code}" if code else "")
    if isinstance(exc, TimeoutError):
        return prefix + ": Zeitlimit erreicht. Der Agentenlauf ist unvollständig."
    return prefix + ": " + advice.get(code, "Verbindung, Modell-ID und Projektzugang prüfen. Fehlerdetails wurden zum Schutz der Eingaben ausgeblendet.")


def probe_connection(model: str, api_key: str) -> dict:
    """Test a tiny text request, without any evidence or agent tool calls."""
    if not model.strip() or not api_key.strip():
        return {"ok": False, "model": model.strip(), "message": "Modell-ID und API-Schlüssel eingeben."}
    from google import genai
    from google.genai import types
    try:
        with genai.Client(api_key=api_key.strip(), http_options=http_options(probe=True)) as client:
            client.models.generate_content(
                model=model.strip(), contents="Antworte nur mit OK.",
                config=types.GenerateContentConfig(max_output_tokens=128),
            )
        return {"ok": True, "model": model.strip(), "message": "Einfacher Textaufruf erfolgreich. Der vollständige Agent mit Werkzeugen muss separat getestet werden."}
    except Exception as exc:
        return {"ok": False, "model": model.strip(), "message": describe_api_error(exc)}
