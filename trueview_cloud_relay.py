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
import socket
import threading
import concurrent.futures
import logging
from logging.handlers import RotatingFileHandler
import argparse
import http.client
import urllib.parse
import cv2

try:
    from ai_engine.enrollment.crypto_util import BiometricVault
except ImportError:
    BiometricVault = None

DEFAULT_CLOUD_API = os.getenv("CLOUD_API_URL", "https://smartclassroom-api-h96b.onrender.com").rstrip("/")
API_TOKEN = os.getenv("AI_API_SECRET_TOKEN", "smartclassroom-secure-ipc-token-2026")

IS_FROZEN = getattr(sys, "frozen", False)
APPDATA_DIR = os.path.join(os.getenv("APPDATA") or os.path.expanduser("~"), "TrueviewCloudRelay")
LOG_DIR = APPDATA_DIR if (IS_FROZEN or not os.path.isdir("storage")) else "storage"
os.makedirs(LOG_DIR, exist_ok=True)

logger = logging.getLogger("TrueviewRelay")
logger.setLevel(logging.INFO)
_handler = RotatingFileHandler(os.path.join(LOG_DIR, "relay.log"), maxBytes=200 * 1024, backupCount=1, encoding="utf-8")
_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
logger.addHandler(_handler)
if sys.stdout is not None:
    logger.addHandler(logging.StreamHandler(sys.stdout))


def _standalone_config_path() -> str:
    os.makedirs(APPDATA_DIR, exist_ok=True)
    return os.path.join(APPDATA_DIR, "config.json")


def load_rtsp_from_saved_config() -> tuple[str, str]:
    config_file = os.path.join("storage", "camera_config.json")
    if os.path.exists(config_file) and BiometricVault is not None:
        try:
            with open(config_file, "r", encoding="utf-8") as f:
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
            if rtsp_url:
                return rtsp_url, cfg.get("name") or "Trueview T18290S IP Camera"
        except Exception as e:
            logger.warning(f"Could not read local camera_config.json: {e}")

    standalone_cfg = _standalone_config_path()
    if os.path.exists(standalone_cfg):
        try:
            with open(standalone_cfg, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            if cfg.get("rtspUrl"):
                return cfg["rtspUrl"], cfg.get("name") or "Trueview T18290S IP Camera"
        except Exception as e:
            logger.warning(f"Could not read standalone config: {e}")

    return "", "Trueview T18290S IP Camera"


def prompt_and_save_rtsp() -> tuple[str, str]:
    if sys.stdin is None or not sys.stdin.isatty():
        return "", "Trueview T18290S IP Camera"
    print("\n=== Trueview IP Camera Cloud Relay Setup ===")
    raw = input("Enter Trueview Camera IP (e.g. 10.252.117.180) or full RTSP URL: ").strip()
    if not raw:
        return "", "Trueview T18290S IP Camera"
    if raw.lower().startswith("rtsp://"):
        rtsp_url = raw
    else:
        user = input("Camera Username [admin]: ").strip() or "admin"
        pw = input("Camera Password (press Enter if blank): ").strip()
        rtsp_url = f"rtsp://{user}:{pw}@{raw}:554/ch0_0.264"
    cam_name = "Trueview T18290S IP Camera"
    try:
        with open(_standalone_config_path(), "w", encoding="utf-8") as f:
            json.dump({"rtspUrl": rtsp_url, "name": cam_name}, f, indent=2)
        print(f"Saved camera config to {_standalone_config_path()}\n")
    except Exception as e:
        logger.warning(f"Could not save standalone config: {e}")
    return rtsp_url, cam_name


def _is_tcp_open(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _local_subnets() -> list[str]:
    prefixes = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip.startswith("127.") or ip.startswith("169.254."):
                continue
            prefix = ".".join(ip.split(".")[:3])
            if prefix not in prefixes:
                prefixes.append(prefix)
    except Exception:
        pass
    return prefixes


def discover_rtsp_ip_on_lan(port: int = 554, preferred_last_octet: str = "180") -> str:
    """Quickly scans local /24 Wi-Fi subnets for an open RTSP port (554)."""
    for prefix in _local_subnets():
        # Check preferred last octet first (e.g., .180) in 0.4s
        candidate = f"{prefix}.{preferred_last_octet}"
        if _is_tcp_open(candidate, port, timeout=0.5):
            return candidate
        targets = [f"{prefix}.{i}" for i in range(1, 255) if str(i) != preferred_last_octet]
        def _probe(ip: str):
            return ip if _is_tcp_open(ip, port, timeout=0.35) else None
        with concurrent.futures.ThreadPoolExecutor(max_workers=64) as pool:
            for found in pool.map(_probe, targets):
                if found:
                    return found
    return ""


def resolve_reachable_rtsp(rtsp_url: str, cam_name: str) -> str:
    parsed = urllib.parse.urlsplit(rtsp_url)
    host = parsed.hostname
    port = parsed.port or 554
    if host and _is_tcp_open(host, port, timeout=1.2):
        return rtsp_url
    last_octet = host.split(".")[-1] if host and "." in host else "180"
    logger.warning(f"Camera {host}:{port} unreachable. Scanning local Wi-Fi for Trueview camera...")
    new_ip = discover_rtsp_ip_on_lan(port=port, preferred_last_octet=last_octet)
    if new_ip:
        userinfo = ""
        if parsed.username is not None:
            pw = parsed.password or ""
            userinfo = f"{parsed.username}:{pw}@"
        new_netloc = f"{userinfo}{new_ip}:{port}"
        new_url = urllib.parse.urlunsplit((parsed.scheme, new_netloc, parsed.path, parsed.query, parsed.fragment))
        logger.info(f"Auto-discovered Trueview camera at {new_ip}:{port}!")
        try:
            with open(_standalone_config_path(), "w", encoding="utf-8") as f:
                json.dump({"rtspUrl": new_url, "name": cam_name}, f, indent=2)
        except Exception:
            pass
        return new_url
    return rtsp_url


def main():
    parser = argparse.ArgumentParser(description="Trueview RTSP to HTTPS Cloud Relay")
    parser.add_argument("--rtsp", default=os.getenv("TRUEVIEW_RTSP_URL", ""), help="RTSP URL (optional if saved)")
    parser.add_argument("--cloud", default=DEFAULT_CLOUD_API, help="Cloud API base URL")
    parser.add_argument("--fps", type=float, default=15.0, help="Target relay FPS (default: 15)")
    parser.add_argument("--reconfigure", action="store_true", help="Prompt for a new Trueview IP/RTSP URL")
    args = parser.parse_args()

    rtsp_url = args.rtsp.strip()
    cam_name = "Trueview T18290S IP Camera"
    if args.reconfigure:
        rtsp_url, cam_name = prompt_and_save_rtsp()
    elif not rtsp_url:
        rtsp_url, cam_name = load_rtsp_from_saved_config()
        if not rtsp_url:
            rtsp_url, cam_name = prompt_and_save_rtsp()

    if not rtsp_url:
        logger.error("No RTSP URL configured. Pass --rtsp or enter your Trueview IP when prompted.")
        sys.exit(1)

    parsed_cloud = urllib.parse.urlsplit(args.cloud.rstrip("/"))
    use_https = parsed_cloud.scheme == "https"
    host = parsed_cloud.netloc
    ingest_path = f"{parsed_cloud.path}/camera/frame/ingest"
    frame_interval = 1.0 / max(1.0, args.fps)

    os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp|stimeout;5000000|fflags;nobuffer|flags;low_delay"

    # Latest-frame single-slot buffer so RTSP grab() NEVER blocks on HTTPS upload
    frame_lock = threading.Lock()
    frame_cond = threading.Condition(frame_lock)
    latest_payload = {"bytes": None, "seq": 0}
    stop_event = threading.Event()

    def uploader_worker(worker_id: int):
        conn = None
        last_sent_seq = 0
        while not stop_event.is_set():
            payload = None
            with frame_cond:
                while latest_payload["seq"] == last_sent_seq and not stop_event.is_set():
                    frame_cond.wait(timeout=0.5)
                if stop_event.is_set():
                    break
                payload = latest_payload["bytes"]
                # Claim this sequence immediately so the sibling worker grabs the next newer frame
                last_sent_seq = latest_payload["seq"]
                latest_payload["bytes"] = None

            if not payload:
                continue

            try:
                if conn is None:
                    conn = (
                        http.client.HTTPSConnection(host, timeout=5)
                        if use_https
                        else http.client.HTTPConnection(host, timeout=5)
                    )
                conn.request(
                    "POST",
                    ingest_path,
                    body=payload,
                    headers={
                        "Content-Type": "application/json",
                        "X-App-Token": API_TOKEN,
                        "Connection": "keep-alive"
                    }
                )
                resp = conn.getresponse()
                resp.read()
            except Exception as e:
                logger.debug(f"Worker {worker_id} HTTP push error (reconnecting): {e}")
                try:
                    if conn is not None:
                        conn.close()
                except Exception:
                    pass
                conn = None
                time.sleep(0.2)

    for wid in range(2):
        t = threading.Thread(target=uploader_worker, args=(wid,), daemon=True)
        t.start()

    logger.info(f"Starting Trueview Async Keep-Alive Cloud Relay ({args.fps:.0f} FPS target) -> {args.cloud}{ingest_path}")
    while True:
        cap = None
        try:
            rtsp_url = resolve_reachable_rtsp(rtsp_url, cam_name)
            parsed_active = urllib.parse.urlsplit(rtsp_url)
            if parsed_active.hostname and not _is_tcp_open(parsed_active.hostname, parsed_active.port or 554, timeout=1.5):
                logger.warning("Waiting for Trueview RTSP stream on local Wi-Fi... retrying in 3s")
                time.sleep(3)
                continue

            cap = cv2.VideoCapture(rtsp_url, cv2.CAP_FFMPEG)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            if not cap.isOpened():
                logger.warning("Waiting for Trueview RTSP stream... retrying in 3s")
                cap.release()
                time.sleep(3)
                continue

            logger.info("Connected to Trueview RTSP stream! Pushing frames with Async Keep-Alive...")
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

                # Resize to 480px width & JPEG 55 (~12-15 KB/frame) for fast upload + crisp YuNet detection
                h, w = frame.shape[:2]
                if w > 480:
                    scale = 480.0 / w
                    frame = cv2.resize(frame, (480, int(h * scale)), interpolation=cv2.INTER_AREA)

                ok, jpeg = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 55])
                if not ok:
                    continue

                b64_img = base64.b64encode(jpeg.tobytes()).decode("utf-8")
                payload = json.dumps({
                    "image": f"data:image/jpeg;base64,{b64_img}",
                    "source": "RTSP_RELAY",
                    "name": cam_name
                }).encode("utf-8")

                with frame_cond:
                    latest_payload["bytes"] = payload
                    latest_payload["seq"] += 1
                    frame_cond.notify()
                last_push = now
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
