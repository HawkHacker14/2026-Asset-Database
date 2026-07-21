"""
Production launcher using Waitress.

Works for three deployment styles:
  1. Standalone / NSSM  -> binds LISTEN_HOST:LISTEN_PORT from config (default 0.0.0.0:5001)
  2. IIS reverse proxy  -> set LISTEN_HOST=127.0.0.1; IIS forwards to it
  3. IIS HttpPlatformHandler -> IIS sets HTTP_PLATFORM_PORT; we bind that on 127.0.0.1
"""
import os
import logging
from waitress import serve
from app import app, init_db

logging.basicConfig(level=logging.INFO,
                    format='%(asctime)s [%(levelname)s] %(name)s: %(message)s')

if __name__ == '__main__':
    if not os.environ.get('SECRET_KEY'):
        print("WARNING: SECRET_KEY env var not set. Sessions will not survive restarts.")

    init_db()

    # If IIS HttpPlatformHandler launched us, it picked the port and passes it here.
    # In that mode IIS talks to us over loopback only, so force 127.0.0.1.
    platform_port = os.environ.get('HTTP_PLATFORM_PORT')
    if platform_port:
        host, port = '127.0.0.1', int(platform_port)
    else:
        host = app.config['LISTEN_HOST']
        port = app.config['LISTEN_PORT']

    print(f"Asset Inventory starting on http://{host}:{port}")
    serve(app, host=host, port=port, threads=8)
