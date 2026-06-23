import os
import logging
from pyngrok import ngrok, conf

log = logging.getLogger(__name__)

def start_tunnel(port: int = 8080, timeout: int = 15) -> str:
    authtoken = os.environ.get("NGROK_AUTHTOKEN", "")
    if authtoken:
        conf.get_default().auth_token = authtoken
    tunnel = ngrok.connect(port, "http")
    url = tunnel.public_url.replace("http://", "https://")
    log.info(f"ngrok tunnel: {url}")
    os.environ["WS_PUBLIC_URL"] = url
    return url

def stop_tunnel():
    ngrok.kill()
