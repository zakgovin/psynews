import hashlib
import json
import os
import re
import socket
import ssl
import subprocess
import sys
from contextlib import suppress
from ftplib import FTP, FTP_TLS, Error, error_perm
from io import BytesIO
from pathlib import Path, PurePosixPath
from urllib.request import Request, urlopen
from uuid import uuid4


SITE = "https://gamegestalt.net/psynews/"
MANIFEST = ".psynews-deploy.json"


class ExplicitFTPS(FTP_TLS):
    def ntransfercmd(self, cmd, rest=None):
        data_socket, size = FTP.ntransfercmd(self, cmd, rest)
        try:
            # FTPS servers can require the data socket to resume the control session.
            encrypted = self.context.wrap_socket(
                data_socket, server_hostname=self.host, session=self.sock.session
            )
        except (OSError, ValueError):
            data_socket.close()
            raise
        return encrypted, size


def verified_ptr_name(host, port):
    # Report a name only after forward DNS maps it back to this server and TLS verifies.
    try:
        address = socket.gethostbyname(host)
        candidate = socket.gethostbyaddr(address)[0]
        if candidate.lower().rstrip(".") == host.lower().rstrip("."):
            return None
        if address not in socket.gethostbyname_ex(candidate)[2]:
            return None
        with ExplicitFTPS(timeout=8, context=ssl.create_default_context()) as peer:
            peer.connect(candidate, port)
            peer.auth()
        return candidate
    except (OSError, EOFError, Error):
        return None


def certificate_hint(host, port):
    # This separate connection stops at the handshake and sends no credentials.
    address = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    hints = []
    try:
        peer = subprocess.run(
            ["openssl", "s_client", "-connect", address, "-starttls", "ftp",
             "-servername", host, "-verify_hostname", host, "-showcerts"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=12,
        )
        certificate = re.search(rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", peer.stdout, re.S)
        if certificate:
            names = subprocess.run(
                ["openssl", "x509", "-noout", "-subject", "-nameopt", "RFC2253", "-ext", "subjectAltName"],
                input=certificate.group(), capture_output=True, timeout=4,
            ).stdout.decode("ascii", errors="ignore")
            dns_names = re.findall(r"DNS:([*A-Za-z0-9.-]+)", names)
            if not dns_names:
                dns_names = re.findall(r"(?:subject=|,)CN=([*A-Za-z0-9.-]+)", names)
            if dns_names:
                hints.append("Имена в сертификате FTPS: " + ", ".join(dict.fromkeys(dns_names)))
    except (OSError, subprocess.TimeoutExpired):
        pass
    with suppress(OSError):
        canonical, _, _ = socket.gethostbyname_ex(host)
        if canonical.lower().rstrip(".") != host.lower().rstrip("."):
            hints.append(f"Каноническое DNS-имя хоста: {canonical}")
    if verified := verified_ptr_name(host, port):
        hints.append(f"Имя этого сервера с проверенной цепочкой и именем TLS: {verified}")
    return "; ".join(hints)


def required(*names):
    values = tuple(os.environ.get(name, "") for name in names)
    missing = [name for name, value in zip(names, values) if not value]
    if missing:
        raise ValueError(f"GitHub Actions не передал параметры {', '.join(missing)}")
    return values


def check_public_file(site, path, expected):
    url = f"{site}{path}?check={uuid4().hex}"
    request = Request(url, headers={"Cache-Control": "no-cache", "Accept-Encoding": "identity"})
    try:
        with urlopen(request, timeout=15) as response:
            if response.geturl() == url and response.read(len(expected) + 1) == expected:
                return
    except OSError as error:
        raise ValueError(f"Не удалось подтвердить файл по HTTPS: {site}{path} ({error})") from None
    raise ValueError(f"Публичный адрес вернул другой файл или перенаправление: {site}{path}")


def unavailable(error):
    return str(error).startswith("550 ")


def remove_remote(ftp, path):
    try:
        ftp.delete(str(path))
    except error_perm as error:
        if not unavailable(error):
            raise


def verify_target(ftp, site):
    probe = PurePosixPath(f"psynews-probe-{uuid4().hex}.txt")
    proof = uuid4().hex.encode("ascii")
    try:
        put_file(ftp, probe, b"")
        put_file(ftp, probe, proof)
        check_public_file(site, probe, proof)
    finally:
        remove_remote(ftp, probe)


def read_manifest(ftp):
    buffer = BytesIO()
    try:
        ftp.retrbinary(f"RETR {MANIFEST}", buffer.write)
    except error_perm as error:
        if unavailable(error):
            return {}
        raise

    try:
        manifest = json.loads(buffer.getvalue())
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return manifest if isinstance(manifest, dict) else {}


def ensure_directory(ftp, directory, prepared):
    if directory in prepared:
        return
    ensure_directory(ftp, directory.parent, prepared)
    try:
        ftp.mkd(str(directory))
    except error_perm as error:
        if not unavailable(error):
            raise
        entries = dict(ftp.mlsd(str(directory.parent)))
        # MLSD uses text mode, but SIZE must report the size of the binary transfer.
        ftp.voidcmd("TYPE I")
        if entries.get(directory.name, {}).get("type") != "dir":
            raise ValueError(f"Недоступен каталог на хостинге: {directory}") from error
    prepared.add(directory)


def put_file(ftp, path, data):
    temporary = path.with_name(f".psynews-{uuid4().hex}.tmp")
    try:
        ftp.storbinary(f"STOR {temporary}", BytesIO(data))
        ftp.rename(str(temporary), str(path))
    except (Error, OSError, EOFError):
        with suppress(Error, OSError, EOFError):
            remove_remote(ftp, temporary)
        raise


def remote_size(ftp, path):
    try:
        return ftp.size(str(path))
    except error_perm as error:
        if unavailable(error):
            return None
        raise


def deployment_order(path):
    if path == PurePosixPath("index.html"):
        return 3
    if path == PurePosixPath("pagefind/pagefind-entry.json"):
        return 2
    return int(path.suffix == ".html")


def deploy(ftp, build, site, check_only=False):
    verify_target(ftp, site)
    print(f"Каталог доступен по адресу {site}")
    if check_only:
        return

    previous = read_manifest(ftp)
    files = sorted(
        (PurePosixPath(path.relative_to(build).as_posix()) for path in build.rglob("*") if path.is_file()),
        key=lambda path: (deployment_order(path), str(path)),
    )
    manifest = {}
    prepared = {PurePosixPath(".")}
    uploaded = 0

    for path in files:
        source = build / path
        data = source.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        manifest[str(path)] = digest
        ensure_directory(ftp, path.parent, prepared)
        if previous.get(str(path)) == digest and remote_size(ftp, path) == len(data):
            continue
        put_file(ftp, path, data)
        uploaded += 1

    for route in ("", "about/"):
        check_public_file(site, route, (build / route / "index.html").read_bytes())
    if previous != manifest:
        put_file(ftp, PurePosixPath(MANIFEST), json.dumps(manifest, sort_keys=True).encode("utf-8"))
    print(f"Передано файлов: {uploaded} из {len(files)}")


def main():
    build = Path(sys.argv[1])
    if not (build / "index.html").is_file() or not (build / "about/index.html").is_file():
        raise ValueError("Сборка отсутствует или неполна")
    host, user, password = required("PSYNEWS_FTPS_HOST", "PSYNEWS_FTPS_USER", "PSYNEWS_FTPS_PASSWORD")
    port = int(os.environ.get("PSYNEWS_FTPS_PORT") or "21")
    directory = PurePosixPath(os.environ.get("PSYNEWS_FTPS_DIRECTORY") or "/")
    if not directory.is_absolute() or ".." in directory.parts:
        raise ValueError("PSYNEWS_FTPS_DIRECTORY должен быть абсолютным путём внутри FTPS")

    with ExplicitFTPS(timeout=30, context=ssl.create_default_context()) as ftp:
        ftp.connect(host, port)
        try:
            ftp.auth()
        except ssl.SSLCertVerificationError as error:
            if error.verify_code == 62 and (hint := certificate_hint(host, port)):
                error.add_note(hint)
            raise
        ftp.login(user, password)
        ftp.prot_p()
        ftp.cwd(str(directory))
        deploy(ftp, build, SITE, check_only=os.environ.get("PSYNEWS_CHECK_ONLY") == "true")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, EOFError, Error) as error:
        message = "\n".join((str(error) or type(error).__name__, *getattr(error, "__notes__", ())))
        for name in ("PSYNEWS_FTPS_PASSWORD", "PSYNEWS_FTPS_USER"):
            if value := os.environ.get(name):
                message = message.replace(value, "[скрыто]")
        if os.environ.get("GITHUB_ACTIONS") == "true":
            escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            print(f"::error title=PsyNews FTPS::{escaped}")
        raise SystemExit(message) from None
