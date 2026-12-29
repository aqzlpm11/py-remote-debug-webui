"""Build the unpacked extension and release archive with a stable Chrome ID."""
import base64
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED


def build():
    root = Path(__file__).resolve().parent
    source = root / "ai-bridge"
    manifest = json.loads((source / "manifest.template.json").read_text("utf-8"))
    pem = (source / "public.pem").read_text("ascii").strip().splitlines()
    if pem[0] != "-----BEGIN PUBLIC KEY-----" or pem[-1] != "-----END PUBLIC KEY-----":
        raise ValueError("Expected an SPKI public key")
    public = base64.b64decode("".join(pem[1:-1]), validate=True)
    extension_id = hashlib.sha256(public).hexdigest()[:32].translate(
        str.maketrans("0123456789abcdef", "abcdefghijklmnop"))
    if extension_id != "ombefjgajceokmcjfhamebhokehokkkg":
        raise ValueError("Unexpected AI Bridge extension ID")
    manifest["key"] = base64.b64encode(public).decode("ascii")
    output = source / "manifest.json"
    output.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", "utf-8")
    dist = root / "dist"
    dist.mkdir(exist_ok=True)
    with ZipFile(dist / "ai-bridge.zip", "w", ZIP_DEFLATED) as archive:
        for item in sorted(source.iterdir()):
            if item == output or item.suffix in {".html", ".js", ".css"}:
                archive.write(item, item.name)


if __name__ == "__main__":
    build()
