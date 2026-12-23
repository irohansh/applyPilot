import uvicorn

from .config import load_settings
from .main import create_app

if __name__ == "__main__":
    s = load_settings()
    if s.host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("Refusing to bind to a non-local address: this app has no login.")
    uvicorn.run(create_app(s), host=s.host, port=s.port)
