"""Direct Gemini check. Run: python test_gemini.py"""
import os
import time
from dotenv import load_dotenv
from google import genai
from google.genai import types


def main():
    # Load .env from the same folder as this file (override stale shell env vars)
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"), override=True)

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
    timeout_seconds = int(os.getenv("GEMINI_TIMEOUT_SECONDS", "30") or "30")

    print("Key loaded:", "yes" if api_key else "NO (missing)", "| length:", len(api_key))
    print("Model:", model)
    print("Timeout:", f"{timeout_seconds}s")

    if not api_key or api_key == "your_api_key_here":
        print("Failed: GEMINI_API_KEY is missing in .env")
        return 1

    # HttpOptions.timeout expects milliseconds (30s = 30,000 ms).
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=timeout_seconds * 1000),
    )
    start = time.time()
    try:
        response = client.models.generate_content(model=model, contents="Reply with the word OK.")
        print("Reply:", (response.text or "").strip())
        print(f"Took {time.time() - start:.1f} seconds")
        return 0
    except Exception as exc:
        print("Failed:", type(exc).__name__, str(exc)[:300])
        print(f"Took {time.time() - start:.1f} seconds")
        print("Tip: if you see 404 or 503 high demand, update GEMINI_MODEL in .env (for example, gemini-3.5-flash-lite).")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())