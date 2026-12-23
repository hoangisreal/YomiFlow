"""Commands that serve: the local API and the OPDS catalog."""

from __future__ import annotations

import argparse
import secrets
import sys
import time

from yomiflow.interfaces.cli.output import ExitCode, _say_error, _say_warning
from yomiflow.usecases.config import Settings

LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


def _serve(args: argparse.Namespace, settings: Settings) -> int:
    import uvicorn

    from yomiflow.interfaces.sidecar import LOOPBACK_ORIGIN
    from yomiflow.interfaces.web.app import create_app

    if args.host not in LOOPBACK:
        # The API spends your keys and reads your secret store: never on the network.
        _say_error(
            f"không nghe trên {args.host}: chỉ dùng địa chỉ loopback (127.0.0.1, localhost, ::1)"
        )
        return ExitCode.USAGE
    bad = [o for o in args.origin if not LOOPBACK_ORIGIN.fullmatch(o)]
    if bad:
        _say_error(f"--origin phải là một origin http loopback, không phải {bad[0]!r}")
        return ExitCode.USAGE
    # Loopback is not a guard against other local programs; the token is (as for the sidecar).
    token = secrets.token_urlsafe(32)
    netloc = f"[{args.host}]" if ":" in args.host else args.host  # IPv6 needs brackets in URLs
    base = f"http://{netloc}:{args.port}"
    print(f"YomiFlow API: {base}/api/v1  (header: Authorization: Bearer {token})")
    if args.origin:
        dev = f"VITE_API_BASE={base} VITE_API_TOKEN={token}"
        print(f"browser dev: {dev} pnpm --dir desktop/app dev")
    app = create_app(settings, access_token=token, origins=args.origin)
    # log_config=None: uvicorn adds no handlers of its own, so its records reach the root
    # handler that carries the key-redacting filter. An open /api/v1/events stream never ends by
    # itself, so Ctrl-C would wait on it without a shutdown cap (same as the sidecar).
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        log_level="warning",
        log_config=None,
        timeout_graceful_shutdown=1,
    )
    return 0


def _share(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.interfaces.web.opds import OpdsShare

    port = settings.opds_port if args.port is None else args.port
    if not 0 <= port <= 65535:  # 0: any free port
        _say_error(f"--port phải từ 0 đến 65535, không phải {port}")
        return ExitCode.USAGE
    share = OpdsShare(settings.out_dir, port)
    view = share.start()  # a taken port raises SharingError (an OSError): one line, exit 1
    _say_warning(
        "ai cùng mạng Wi-Fi có mã PIN đều tải được các sách đã xuất trong "
        f"{settings.out_dir}; kết nối không mã hóa (HTTP), người khác trong mạng có thể đọc "
        "được mã PIN: chỉ dùng trong mạng nhà, tắt khi xong (Ctrl+C)"
    )
    print("Đang chia sẻ sách qua OPDS (chỉ đọc). Thêm địa chỉ này vào KOReader / Moon+ Reader:")
    for url in view.urls or [f"http://<địa-chỉ-IP-máy-này>:{view.port}/opds"]:
        print(f"  {url}")
    if not view.urls:
        _say_warning("không tìm thấy địa chỉ mạng LAN của máy này; kiểm tra Wi-Fi")
    print(f"Tên đăng nhập: {view.user}")
    print(f"Mã PIN: {view.pin}")
    try:
        while share.status().running:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nđã dừng chia sẻ", file=sys.stderr)
        return 0
    finally:
        share.stop()
    _say_error("máy chủ OPDS đã dừng bất ngờ")
    return 1
