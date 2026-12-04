import os
import shutil
import smtplib
import ssl
import subprocess
import sys
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
STAGING_DIR = ROOT_DIR / ".p4a_app_src"
BUILD_ASSETS_DIR = ROOT_DIR / ".p4a_build_assets"
OUTPUT_DIR = ROOT_DIR / "dist_apk"

APP_NAME = "Family Home Share"
APP_PACKAGE = "com.local.familyhomeshare"
DIST_NAME = "familyhomeshare"


def resolve_version() -> tuple[str, int]:
    """Generate an auto-incrementing versionName and integer versionCode."""
    base_version = os.getenv("APP_BASE_VERSION", "17.2").strip()
    run_number_raw = os.getenv("GITHUB_RUN_NUMBER", "").strip()

    if run_number_raw.isdigit():
        numeric_version = int(run_number_raw)
    else:
        numeric_version = int(datetime.now(timezone.utc).strftime("%y%m%d%H%M"))

    version_name = os.getenv("APP_VERSION", f"{base_version}.{numeric_version}").strip()
    return version_name, numeric_version


def resolve_app_icon() -> Path | None:
    """Find the uploaded icon and normalize it to a 512x512 RGBA PNG for p4a."""
    candidates = []
    custom_icon = os.getenv("APP_ICON", "").strip()
    if custom_icon:
        candidates.append(ROOT_DIR / custom_icon)

    for name in (
        "icon.png",
        "app_icon.png",
        "logo.png",
        "icon.jpg",
        "icon.jpeg",
        "app_icon.jpg",
        "icon.webp",
    ):
        candidates.append(ROOT_DIR / name)
        candidates.append(ROOT_DIR / "assets" / name)

    source_icon = next((p for p in candidates if p.is_file()), None)
    if source_icon is None:
        print("WARNING: No icon.png found in repository root; building with default icon.")
        return None

    BUILD_ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    processed_icon = BUILD_ASSETS_DIR / "ic_launcher.png"

    try:
        from PIL import Image

        with Image.open(source_icon) as img:
            img = img.convert("RGBA").resize((512, 512), Image.Resampling.LANCZOS)
            img.save(processed_icon, format="PNG")
        print(f"Prepared 512x512 PNG app icon from {source_icon.name}")
    except ImportError:
        if source_icon.suffix.lower() != ".png":
            raise RuntimeError(
                f"Pillow is required to convert {source_icon.name} to PNG."
            )
        shutil.copy2(source_icon, processed_icon)
        print(f"Using PNG app icon: {source_icon.name}")

    return processed_icon


def patch_p4a_no_isolation() -> None:
    """Ensure p4a installs wheel into hostpython3 and builds wheels without isolation."""
    import pythonforandroid.recipe as recipe_mod

    recipe_path = Path(recipe_mod.__file__)
    code = recipe_path.read_text(encoding="utf-8")
    modified = False

    if '"--wheel",' in code and "--no-isolation" not in code:
        code = code.replace('"--wheel",', '"--wheel", "--no-isolation",', 1)
        modified = True

    if '"build[virtualenv]"' in code and '"build[virtualenv]", "wheel"' not in code:
        code = code.replace('"build[virtualenv]"', '"build[virtualenv]", "wheel"')
        modified = True
    elif "'build[virtualenv]'" in code and "'build[virtualenv]', 'wheel'" not in code:
        code = code.replace("'build[virtualenv]'", "'build[virtualenv]', 'wheel'")
        modified = True

    if modified:
        recipe_path.write_text(code, encoding="utf-8")
        print(f"Patched {recipe_path} with --no-isolation and hostpython wheel", flush=True)

    p4a_root = Path.home() / ".local" / "share" / "python-for-android"
    host_pip = (
        p4a_root
        / "build/other_builds/hostpython3/desktop/hostpython3/native-build/root/usr/local/bin/pip3"
    )
    if host_pip.exists():
        subprocess.run(
            [
                str(host_pip),
                "install",
                "--upgrade",
                "setuptools>=40.8.0",
                "wheel",
                "Cython>=0.29,<3.1",
            ],
            check=True,
        )

    for android_dir in p4a_root.glob("build/other_builds/android*/*/android"):
        pyproject = android_dir / "pyproject.toml"
        pyproject.write_text(
            '[build-system]\nrequires = ["setuptools>=40.8.0", "wheel", "Cython>=0.29,<3.1"]\n'
            'build-backend = "setuptools.build_meta"\n',
            encoding="utf-8",
        )


def prepare_app_sources() -> Path:
    """Stage server.py, host.html, index.html, and assets into a clean private directory."""
    required_files = ["server.py", "host.html", "index.html"]
    for fname in required_files:
        if not (ROOT_DIR / fname).exists():
            raise FileNotFoundError(f"{fname} was not found in the repository root.")

    if STAGING_DIR.exists():
        shutil.rmtree(STAGING_DIR)
    STAGING_DIR.mkdir(parents=True)

    for fname in required_files:
        shutil.copy2(ROOT_DIR / fname, STAGING_DIR / fname)

    main_file = ROOT_DIR / "main.py"
    if main_file.exists():
        shutil.copy2(main_file, STAGING_DIR / "main.py")
    else:
        shutil.copy2(ROOT_DIR / "server.py", STAGING_DIR / "main.py")

    for folder_name in ("static", "templates", "assets"):
        src_folder = ROOT_DIR / folder_name
        if src_folder.is_dir():
            shutil.copytree(src_folder, STAGING_DIR / folder_name)

    icon_names = {"icon.png", "app_icon.png", "logo.png", "icon.jpg", "icon.jpeg"}
    for ext in ("*.html", "*.css", "*.js", "*.json", "*.png", "*.jpg", "*.ico"):
        for asset in ROOT_DIR.glob(ext):
            if asset.name.lower() not in icon_names and not (STAGING_DIR / asset.name).exists():
                shutil.copy2(asset, STAGING_DIR / asset.name)

    return STAGING_DIR


def build_apk(
    private_dir: Path,
    version_name: str,
    numeric_version: int,
    icon_path: Path | None,
) -> Path:
    """Build the Android APK using python-for-android."""
    if OUTPUT_DIR.exists():
        shutil.rmtree(OUTPUT_DIR)
    OUTPUT_DIR.mkdir(parents=True)

    p4a_dists = Path.home() / ".local" / "share" / "python-for-android" / "dists"
    if p4a_dists.exists():
        for old_apk in p4a_dists.rglob("*.apk"):
            old_apk.unlink()

    app_port = os.getenv("APP_PORT", "5000").strip()
    requirements = os.getenv(
        "P4A_REQUIREMENTS",
        "python3==3.11.6,hostpython3==3.11.6,android,pyjnius,qrcode",
    )

    permissions = [
        "INTERNET",
        "ACCESS_NETWORK_STATE",
        "ACCESS_WIFI_STATE",
        "CHANGE_WIFI_STATE",
        "WAKE_LOCK",
        "READ_EXTERNAL_STORAGE",
        "WRITE_EXTERNAL_STORAGE",
        "MANAGE_EXTERNAL_STORAGE",
    ]

    cmd = [
        "p4a",
        "apk",
        "--private",
        str(private_dir),
        f"--package={APP_PACKAGE}",
        f"--name={APP_NAME}",
        f"--version={version_name}",
        f"--numeric-version={numeric_version}",
        "--bootstrap=webview",
        f"--port={app_port}",
        f"--requirements={requirements}",
        "--arch=arm64-v8a",
        f"--dist_name={DIST_NAME}",
    ]

    for perm in permissions:
        cmd.extend(["--permission", perm])

    if icon_path is not None:
        cmd.append(f"--icon={icon_path}")

    print("Running command:", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=OUTPUT_DIR, stderr=subprocess.STDOUT, check=True)

    apks = list(OUTPUT_DIR.glob("*.apk")) + list(p4a_dists.rglob("*.apk"))
    if not apks:
        raise RuntimeError("Build finished, but no .apk file was found.")

    built_apk = max(apks, key=lambda p: p.stat().st_mtime)
    final_apk = OUTPUT_DIR / f"FamilyHomeShare-v{version_name}.apk"
    shutil.copy2(built_apk, final_apk)

    print(f"APK ready: {final_apk} ({final_apk.stat().st_size / (1024 * 1024):.2f} MB)")
    return final_apk


def _send_smtp(msg: EmailMessage, smtp_server: str, smtp_port: int, smtp_user: str, smtp_pass: str) -> None:
    context = ssl.create_default_context()
    if smtp_port == 465:
        with smtplib.SMTP_SSL(smtp_server, smtp_port, context=context) as server:
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
    else:
        with smtplib.SMTP(smtp_server, smtp_port) as server:
            server.starttls(context=context)
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)


def send_email_with_apk(apk_path: Path, version_name: str, numeric_version: int) -> None:
    """Email the compiled APK as an attachment via SMTP, falling back to a link if blocked."""
    smtp_server = os.getenv("SMTP_SERVER", "smtp.gmail.com").strip()
    smtp_port = int(os.getenv("SMTP_PORT", "465").strip())
    smtp_user = os.environ["SMTP_USERNAME"].strip()
    smtp_pass = os.environ["SMTP_PASSWORD"].strip()
    recipients = [
        addr.strip() for addr in os.environ["RECIPIENT_EMAIL"].split(",") if addr.strip()
    ]
    attach_apk = os.getenv("EMAIL_ATTACH_APK", "true").strip().lower() in ("1", "true", "yes")

    commit_sha = os.getenv("GITHUB_SHA", "manual")[:7]
    repo_name = os.getenv("GITHUB_REPOSITORY", "local-repo")
    run_id = os.getenv("GITHUB_RUN_ID", "")
    run_url = (
        f"https://github.com/{repo_name}/actions/runs/{run_id}"
        if run_id
        else "Local build"
    )
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    base_body = (
        f"Your updated Android APK for {APP_NAME} has finished building.\n\n"
        f"App Name: {APP_NAME}\n"
        f"Version: {version_name} (Build #{numeric_version})\n"
        f"Repository: {repo_name}\n"
        f"Commit: {commit_sha}\n"
        f"Built at: {timestamp}\n"
        f"File: {apk_path.name}\n"
        f"Download Artifact: {run_url}\n"
    )

    msg = EmailMessage()
    msg["Subject"] = f"[{APP_NAME}] v{version_name} Android APK Ready ({commit_sha})"
    msg["From"] = smtp_user
    msg["To"] = ", ".join(recipients)
    msg.set_content(base_body)

    if attach_apk:
        with open(apk_path, "rb") as f:
            msg.add_attachment(
                f.read(),
                maintype="application",
                subtype="vnd.android.package-archive",
                filename=apk_path.name,
            )

    try:
        _send_smtp(msg, smtp_server, smtp_port, smtp_user, smtp_pass)
        print(f"Successfully emailed {apk_path.name} to {', '.join(recipients)}")
    except smtplib.SMTPException as exc:
        if not attach_apk:
            raise
        print(f"WARNING: Mail server rejected .apk attachment ({exc}); sending link-only email instead.")
        fallback = EmailMessage()
        fallback["Subject"] = f"[{APP_NAME}] v{version_name} Android APK Ready ({commit_sha})"
        fallback["From"] = smtp_user
        fallback["To"] = ", ".join(recipients)
        fallback.set_content(
            base_body
            + "\nNote: Your email provider blocked the .apk attachment. "
            "Use the Download Artifact link above to download the APK.\n"
        )
        _send_smtp(fallback, smtp_server, smtp_port, smtp_user, smtp_pass)
        print("Successfully emailed download link")


def main() -> None:
    version_name, numeric_version = resolve_version()
    print(f"Building {APP_NAME} v{version_name} (versionCode={numeric_version})", flush=True)

    patch_p4a_no_isolation()
    icon_path = resolve_app_icon()
    staged_dir = prepare_app_sources()
    apk_path = build_apk(staged_dir, version_name, numeric_version, icon_path)
    send_email_with_apk(apk_path, version_name, numeric_version)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        sys.exit(1)
