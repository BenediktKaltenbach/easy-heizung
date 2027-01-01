"""Baut web/easy-heizung.apk, ganz ohne Android Studio.

    python baue_apk.py <build-tools-Ordner> <platform-Ordner> <Java-bin-Ordner>

Der Signaturschlüssel liegt außerhalb des Projekts. Ohne ihn lassen sich spätere
Versionen nicht als Update installieren, also gut aufheben.
"""

import secrets
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HIER = Path(__file__).resolve().parent
ZIEL = HIER.parent / "web" / "easy-heizung.apk"
SCHLUESSEL = Path.home() / ".android" / "easy-heizung.p12"
KENNWORT = SCHLUESSEL.with_suffix(".txt")


def rufe(*befehl):
    subprocess.run([str(b) for b in befehl], check=True)


def main():
    werkzeug, plattform, java = (Path(p).resolve() for p in sys.argv[1:4])
    android = plattform / "android.jar"
    if not SCHLUESSEL.exists():
        SCHLUESSEL.parent.mkdir(exist_ok=True)
        KENNWORT.write_text(secrets.token_urlsafe(24), encoding="ascii")
        rufe(java / "keytool", "-genkeypair", "-keystore", SCHLUESSEL, "-storetype", "PKCS12", "-alias", "easy",
             "-keyalg", "RSA", "-keysize", "3072", "-validity", "10000", "-dname", "CN=easy-Heizung",
             "-storepass:file", KENNWORT)
    with tempfile.TemporaryDirectory() as ordner:
        bau = Path(ordner)
        rufe(werkzeug / "aapt2", "compile", "--dir", HIER / "res", "-o", bau / "res.zip")
        rufe(werkzeug / "aapt2", "link", "-I", android, "--manifest", HIER / "AndroidManifest.xml",
             "-o", bau / "roh.apk", bau / "res.zip")
        klassen = bau / "klassen"
        rufe(java / "javac", "-encoding", "UTF-8", "-source", "11", "-target", "11", "-Xlint:-options",
             "-classpath", android, "-d", klassen, *HIER.glob("src/**/*.java"))
        rufe(java / "java", "-cp", werkzeug / "lib" / "d8.jar", "com.android.tools.r8.D8", "--release",
             "--min-api", "26", "--lib", android, "--output", bau, *klassen.rglob("*.class"))
        with zipfile.ZipFile(bau / "roh.apk", "a", zipfile.ZIP_DEFLATED) as apk:
            apk.write(bau / "classes.dex", "classes.dex")
        rufe(werkzeug / "zipalign", "-f", "4", bau / "roh.apk", bau / "fertig.apk")
        rufe(java / "java", "-jar", werkzeug / "lib" / "apksigner.jar", "sign", "--ks", SCHLUESSEL,
             "--ks-pass", f"file:{KENNWORT}", "--min-sdk-version", "26", bau / "fertig.apk")
        shutil.copyfile(bau / "fertig.apk", ZIEL)
    print(f"{ZIEL} ({ZIEL.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
