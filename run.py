import os
import sys
from app import create_app

app = create_app()

if __name__ == "__main__":
    cli_port = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].isdigit() else None
    port = int(cli_port or os.environ.get("PORT", 5050))
    debug = os.environ.get("FLASK_ENV", "development") == "development"
    app.run(host="0.0.0.0", port=port, debug=debug)
