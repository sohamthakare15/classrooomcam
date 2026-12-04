"""
Trueview Cloud Relay Bridge (Persistent Keep-Alive HTTPS).
Runs on a PC on the same local Wi-Fi/LAN as the Trueview IP Camera,
reads the H.265 RTSP stream via OpenCV FFmpeg, and pushes frames over a persistent
Keep-Alive HTTPS connection to the Render cloud AI backend for minimal latency.
"""
import os
import sys
import json
import time
import base64
import logging
from logging.handlers import RotatingFileHandler
import argparse
import http.client
import urllib.parse
import cv2

from ai_engine.enrollment.crypto_util import BiometricVault

DEFAULT_CLOUD_API = os.getenv("CLOUD_API_URL", "https://smartclassroom-api-h96b.onrender.com").rstrip("/")
API_TOKEN = os.getenv("AI_API_SECRET_TOKEN", "smartclassroom-secure-ipc-token-2026")

os.makedirs("storage", exist_ok=True)
logger = logging.getLogger("TrueviewRelay")
logger.setLevel(logging.INFO)
_handler = RotatingFileHandler(os.path.join("storage", "relay.log"), maxBytes=200 * 1024, backupCount=1, encoding="utf-8")
_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
logger.addHandler(_handler)
if sys.stdout is not None:
    logger.addHandler(logging.StreamHandler(sys.stdout))


def load_rtsp_from_saved_config() -> tuple[str, str]:
    config_file = os.path.join("storage", "camera_config.json")
    if not os.path.exists(config_file):
        return "", "Trueview IP Camera (Cloud Relay)"
    try:
        with open(config_file, "r") as f:
            cfg = json.load(f)
        vault = BiometricVault()
        rtsp_url = vault.decrypt_text(cfg.get("rtspUrl", ""))
        password = vault.decrypt_text(cfg.get("password", ""))
        if not rtsp_url and cfg.get("ip"):
            user = cfg.get("username") or ""
            auth = f"{user}:{password}@" if user else ""
            port = cfg.get("port", 554)
            path = cfg.get("streamPath", "/ch0_0.264")
            if not path.startswith("/"):
                path = "/" + path
            rtsp_url = f"rtsp://{auth}{cfg['ip']}:{port}{path}"
        return rtsp_url, cfg.get("name") or "Trueview IP Camera (Cloud Relay)"
    except Exception as e:
        print(f"[Relay] Could not read saved camera config: {e}")
        return "", "Trueview IP Camera (Cloud Relay)"


def main():
    parser = argparse.ArgumentParser(description="Trueview RTSP to HTTPS Cloud Relay")
    parser.add_argument("--rtsp", default=os.getenv("TRUEVIEW_RTSP_URL", ""), help="RTSP URL (optional if saved in Camera Settings)")
    parser.add_argument("--cloud", default=DEFAULT_CLOUD_API, help="Cloud API base URL")
    parser.add_argument("--fps", type=float, default=8.0, help="Target relay FPS (default: 8)")
    args = parser.parse_args()

    rtsp_url = args.rtsp.strip()
    cam_name = "Trueview IP Camera (Cloud Relay)"
    if not rtsp_url:
        rtsp_url, cam_name = load_rtsp_from_saved_config()

    if not rtsp_url:
        print("[Relay] No RTSP URL configured. Connect your Trueview camera in Camera Settings first or pass --rtsp.")
        sys.exit(1)

    parsed_cloud = urllib.parse.urlsplit(args.cloud.rstrip("/"))
    use_https = parsed_cloud.scheme == "https"
    host = parsed_cloud.netloc
    ingest_path = f"{parsed_cloud.path}/camera/frame/ingest"
    frame_interval = 1.0 / max(1.0, args.fps)

    os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp|stimeout;5000000|fflags;nobuffer|flags;low_delay"

    conn = None

    def get_conn():
        nonlocal conn
        if conn is None:
            conn = (
                http.client.HTTPSConnection(host, timeout=6)
                if use_https
                else http.client.HTTPConnection(host, timeout=6)
            )
        return conn

    logger.info(f"Starting Trueview Keep-Alive Cloud Relay -> {args.cloud}{ingest_path}")
    while True:
        cap = None
        try:
            cap = cv2.VideoCapture(rtsp_url, cv2.CAP_FFMPEG)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            if not cap.isOpened():
                logger.warning("Waiting for Trueview RTSP stream... retrying in 3s")
                cap.release()
                time.sleep(3)
                continue

            logger.info("Connected to Trueview RTSP stream! Pushing frames with Keep-Alive...")
            last_push = 0.0
            while True:
                if not cap.grab():
                    logger.warning("Stream dropped. Reconnecting...")
                    break
                now = time.time()
                if now - last_push < frame_interval:
                    continue
                ret, frame = cap.retrieve()
                if not ret or frame is None:
                    continue

                # Resize to 512px width for ultra-low-latency upload & crisp YuNet detection
                h, w = frame.shape[:2]
                if w > 512:
                    scale = 512.0 / w
                    frame = cv2.resize(frame, (512, int(h * scale)), interpolation=cv2.INTER_AREA)

                ok, jpeg = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 65])
                if not ok:
                    continue

                b64_img = base64.b64encode(jpeg.tobytes()).decode("utf-8")
                payload = json.dumps({
                    "image": f"data:image/jpeg;base64,{b64_img}",
                    "source": "RTSP_RELAY",
                    "name": cam_name
                }).encode("utf-8")

                try:
                    c = get_conn()
                    c.request(
                        "POST",
                        ingest_path,
                        body=payload,
                        headers={
                            "Content-Type": "application/json",
                            "X-App-Token": API_TOKEN,
                            "Connection": "keep-alive"
                        }
                    )
                    resp = c.getresponse()
                    resp.read()
                    last_push = now
                except Exception as e:
                    logger.debug(f"HTTP push error (reconnecting): {e}")
                    try:
                        if conn is not None:
                            conn.close()
                    except Exception:
                        pass
                    conn = None
                    time.sleep(0.3)
        except Exception as e:
            logger.error(f"Unexpected relay loop error: {e}")
            time.sleep(3)
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass

        cap.release()
        time.sleep(1.5)


if __name__ == "__main__":
    main()
