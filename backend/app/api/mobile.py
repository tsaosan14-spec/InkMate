"""手机局域网扫码秒传笔记照片 API 路由实现。"""

from __future__ import annotations

from collections import OrderedDict
import io
import ipaddress
from pathlib import Path
import secrets
import socket
import time
from typing import Any

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import Response
from PIL import Image, UnidentifiedImageError

from app.config import ALLOWED_CONTENT_TYPES, MAX_UPLOAD_BYTES
from app.core.qr import generate_qr_svg

router = APIRouter(tags=["mobile"])

# 移动端传图临时会话配置：最多同时保留 8 个会话，单个有效期 10 分钟
_MAX_MOBILE_SESSIONS = 8
_SESSION_TTL_SECONDS = 600
_MOBILE_SESSIONS: OrderedDict[str, dict[str, Any]] = OrderedDict()

_ALLOWED_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
_SUFFIX_TO_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


# 代理 TUN 虚拟网卡常用基准网段（RFC 2544: 198.18.0.0 ~ 198.19.255.255）
_PROXY_TUN_NETWORK = ipaddress.IPv4Network("198.18.0.0/15")
_LAN_NET_192 = ipaddress.IPv4Network("192.168.0.0/16")
_LAN_NET_10 = ipaddress.IPv4Network("10.0.0.0/8")
_LAN_NET_172 = ipaddress.IPv4Network("172.16.0.0/12")


def _pick_best_lan_ip(candidates: list[str]) -> str:
    """
    从候选 IPv4 列表中过滤虚拟/无效地址，并按真实局域网优先级选出最佳 IP：
    - 严格过滤：127.0.0.0/8（回环）、169.254.0.0/16（链路本地）、
      198.18.0.0/15（代理 TUN 虚拟网卡）、0.0.0.0、多播及广播地址；
    - 优先级：非 .1 结尾的真实局域网终端地址（规避 VMware/WSL/Hyper-V/热点共享等 .1 虚拟网关）
      优先于 .1 结尾地址；同级内按 192.168.x.x > 10.x.x.x > 172.16~31.x.x > 其他合法单播 IPv4；
    - 无匹配时回退 127.0.0.1。
    """
    best_rank: tuple[int, int] | None = None
    best_ip: str | None = None
    seen: set[str] = set()

    for raw in candidates or []:
        ip_str = str(raw or "").strip()
        if not ip_str or ip_str in seen:
            continue
        seen.add(ip_str)

        try:
            addr = ipaddress.IPv4Address(ip_str)
        except ValueError:
            continue

        if (
            addr.is_loopback
            or addr.is_link_local
            or addr.is_unspecified
            or addr.is_multicast
            or addr in _PROXY_TUN_NETWORK
            or ip_str == "255.255.255.255"
        ):
            continue

        if addr in _LAN_NET_192:
            net_rank = 0
        elif addr in _LAN_NET_10:
            net_rank = 1
        elif addr in _LAN_NET_172:
            net_rank = 2
        else:
            net_rank = 3

        # 主机位为 .1 的地址多为 VMware/WSL/Hyper-V/ICS 虚拟网关，降低其优先级
        is_dot1_gateway = 1 if addr.packed[3] == 1 else 0
        rank = (is_dot1_gateway, net_rank)

        if best_rank is None or rank < best_rank:
            best_rank = rank
            best_ip = ip_str

    return best_ip or "127.0.0.1"


def _probe_udp_source_ip(target_host: str, target_port: int = 80) -> str | None:
    """利用本地 UDP socket 路由查表获取源 IPv4（不实际发送网络包）。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((target_host, target_port))
        return sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()


def _detect_lan_ip() -> str:
    """
    综合探测本机真实局域网 IPv4（自动避开 Clash/代理 TUN 的 198.18.x.x 虚拟网卡）：
    1. UDP 路由查表探测（公网与常见私网目标，不发包）；
    2. 本机主机名网卡列表（getaddrinfo + gethostbyname_ex）；
    3. 经 _pick_best_lan_ip 按局域网优先级择优，失败回退 127.0.0.1。
    """
    candidates: list[str] = []

    # 1. UDP 路由探测（若开了代理 TUN，8.8.8.8 常返回 198.18.0.1，会被精准过滤；私网目标则更可能命中真实 Wi-Fi 出口）
    for target in ("192.168.1.1", "10.255.255.255", "8.8.8.8"):
        probed = _probe_udp_source_ip(target, 80)
        if probed:
            candidates.append(probed)

    # 2. 枚举本机网卡绑定的 IPv4 地址
    try:
        hostname = socket.gethostname()
    except OSError:
        hostname = ""

    if hostname:
        try:
            for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
                sockaddr = info[4]
                if sockaddr and sockaddr[0]:
                    candidates.append(str(sockaddr[0]))
        except OSError:
            pass

        try:
            _, _, ip_list = socket.gethostbyname_ex(hostname)
            candidates.extend(ip_list)
        except OSError:
            pass

    return _pick_best_lan_ip(candidates)


def _extract_port(request: Request) -> int:
    """优先从请求头 Host 解析监听端口，解析失败回退默认端口 18000。"""
    host_header = (request.headers.get("host") or "").strip()
    if ":" in host_header:
        maybe_port = host_header.rsplit(":", 1)[-1]
        if maybe_port.isdigit():
            return int(maybe_port)
    if request.url.port:
        return int(request.url.port)
    return 18000


def _purge_expired_sessions(now: float | None = None) -> None:
    """清理所有已过期的临时传图会话。"""
    ts = now if now is not None else time.time()
    expired_keys = [
        sid for sid, sess in _MOBILE_SESSIONS.items() if float(sess.get("expires_at", 0.0)) <= ts
    ]
    for sid in expired_keys:
        _MOBILE_SESSIONS.pop(sid, None)


def _resolve_upload_mime(file: UploadFile) -> str:
    """校验上传文件是否为支持的图片格式，并返回标准化的 MIME 类型。"""
    content_type = (file.content_type or "").lower().strip()
    suffix = Path(file.filename or "").suffix.lower()

    if content_type in ALLOWED_CONTENT_TYPES:
        return "image/jpeg" if content_type == "image/jpg" else content_type
    if (not content_type or content_type == "application/octet-stream") and suffix in _ALLOWED_SUFFIXES:
        return _SUFFIX_TO_MIME[suffix]

    raise HTTPException(
        status_code=400,
        detail="不支持的图片格式，请上传 PNG、JPG 或 WEBP 照片。",
    )


def _create_or_refresh_session(request: Request) -> dict[str, Any]:
    """创建 10 分钟有效的手机扫码传图会话，并返回局域网上传链接与离线 SVG 二维码。"""
    now = time.time()
    _purge_expired_sessions(now)

    sid = secrets.token_hex(4)
    while sid in _MOBILE_SESSIONS:
        sid = secrets.token_hex(4)

    _MOBILE_SESSIONS[sid] = {
        "sid": sid,
        "status": "waiting",
        "created_at": now,
        "expires_at": now + _SESSION_TTL_SECONDS,
        "filename": None,
        "media_type": None,
        "image_bytes": None,
    }
    while len(_MOBILE_SESSIONS) > _MAX_MOBILE_SESSIONS:
        _MOBILE_SESSIONS.popitem(last=False)

    lan_ip = _detect_lan_ip()
    port = _extract_port(request)
    upload_url = f"http://{lan_ip}:{port}/mobile.html?sid={sid}"
    qr_svg = generate_qr_svg(upload_url, module_size=6, border=4)

    return {
        "sid": sid,
        "lan_ip": lan_ip,
        "upload_url": upload_url,
        "qr_svg": qr_svg,
        "expires_in": _SESSION_TTL_SECONDS,
    }


@router.get("/api/mobile/session")
def get_mobile_session(request: Request) -> dict[str, Any]:
    """创建手机扫码秒传会话（GET 方式）。"""
    return _create_or_refresh_session(request)


@router.post("/api/mobile/session")
def post_mobile_session(request: Request) -> dict[str, Any]:
    """创建手机扫码秒传会话（POST 方式）。"""
    return _create_or_refresh_session(request)


@router.post("/api/mobile/upload/{sid}")
async def upload_mobile_photo(sid: str, file: UploadFile = File(...)) -> dict[str, Any]:
    """接收手机端拍摄/选择的笔记照片，校验后暂存到对应会话供电脑端即时拉取。"""
    now = time.time()
    _purge_expired_sessions(now)

    sess = _MOBILE_SESSIONS.get(sid)
    if sess is None:
        raise HTTPException(
            status_code=404,
            detail="扫码会话已过期或不存在，请在电脑端重新点击「手机传图」获取新二维码。",
        )

    media_type = _resolve_upload_mime(file)
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="未收到有效图片内容，请重新拍照或选图。")
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        max_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
        raise HTTPException(
            status_code=413,
            detail=f"照片超过大小限制（最大 {max_mb}MB），请压缩后再传。",
        )

    # 快速验证确实为可读图片，防止损坏文件进入工作台
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.verify()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail="照片文件已损坏或无法识别，请重新拍摄。",
        ) from exc

    safe_name = Path(file.filename or "mobile_note.jpg").name or "mobile_note.jpg"
    sess["filename"] = safe_name
    sess["media_type"] = media_type
    sess["image_bytes"] = raw_bytes
    sess["status"] = "ready"
    sess["expires_at"] = now + _SESSION_TTL_SECONDS
    _MOBILE_SESSIONS.move_to_end(sid)

    return {
        "ok": True,
        "filename": safe_name,
        "size": len(raw_bytes),
    }


@router.get("/api/mobile/poll/{sid}")
def poll_mobile_session(sid: str) -> dict[str, Any]:
    """电脑端轮询扫码会话状态：waiting / ready / expired。"""
    now = time.time()
    _purge_expired_sessions(now)

    sess = _MOBILE_SESSIONS.get(sid)
    if sess is None:
        return {
            "status": "expired",
            "filename": None,
            "image_url": None,
        }

    if sess["status"] == "ready" and sess.get("image_bytes"):
        return {
            "status": "ready",
            "filename": sess.get("filename"),
            "image_url": f"/api/mobile/image/{sid}",
        }

    return {
        "status": "waiting",
        "filename": None,
        "image_url": None,
    }


@router.get("/api/mobile/image/{sid}")
def fetch_mobile_image(sid: str) -> Response:
    """电脑端拉取手机刚上传的原图二进制，取完后重置会话为 waiting 支持连续拍下一页。"""
    now = time.time()
    _purge_expired_sessions(now)

    sess = _MOBILE_SESSIONS.get(sid)
    if sess is None:
        raise HTTPException(status_code=404, detail="扫码会话已过期或不存在。")

    raw_bytes = sess.get("image_bytes")
    if not raw_bytes:
        raise HTTPException(status_code=404, detail="当前会话暂无待拉取的照片。")

    media_type = str(sess.get("media_type") or "image/jpeg")

    # 消费后立刻重置回 waiting，释放内存并允许手机端连续拍下一页
    sess["image_bytes"] = None
    sess["filename"] = None
    sess["media_type"] = None
    sess["status"] = "waiting"
    sess["expires_at"] = now + _SESSION_TTL_SECONDS

    return Response(
        content=raw_bytes,
        media_type=media_type,
        headers={"Cache-Control": "no-store"},
    )
