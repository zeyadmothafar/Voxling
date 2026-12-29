# macOS preview build

Use macOS 14 or later and a Python 3.11 or later made for the Mac's processor. The app is built for the processor it is built on: arm64 (Apple Silicon) or x86_64 (Intel). From the repository root, run the following in Terminal.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install . -r packaging/requirements-build.txt
PYTHON=python bash packaging/macos/build.sh
open dist/macos/Voxling.app
```

The build creates `dist/macos/Voxling.app`, a versioned `Voxling-<version>-macos-<arm64 or x86_64>.dmg`, and its SHA-256 checksum next to it. The disk image contains Voxling and an Applications shortcut. The build mounts the image to check its contents, the app signature, architecture, and resources. It then starts the packaged app and its doctor in a temporary profile with Qt offscreen and networking disabled. Successful runs of the macOS preview workflow keep the disk image and checksum for seven days as the `Voxling-macOS-arm64-preview` and `Voxling-macOS-x86_64-preview` artifacts.

`python packaging/macos/run_tests.py` runs the whole test suite on a Mac, each file in its own process. Tests that only Windows can run are listed in `tests/windows_only.py` with their reason.

`python packaging/macos/voice_check.py dist/macos/Voxling.app` lets the built app reach Voxling's voice service with a made-up key, as on a Mac that has no Python. It needs the internet. `Voxling --voice-check` does the same without hiding this Mac's own certificates.

Run the packaged doctor interactively with `dist/macos/Voxling.app/Contents/MacOS/Voxling --doctor`. macOS asks for screen recording, Accessibility, microphone, camera, or Automation permission as you use the corresponding feature. To manage these permissions, open System Settings → Privacy & Security. The local and CI previews use ad-hoc signing. A downloaded preview can trigger a Gatekeeper warning, and ad-hoc builds can require you to grant permissions again after rebuilding.

## Licences

The build writes the licence texts of what is really in the app to `Contents/Resources/voxling/licences`, and a list with every version and the address of Qt's source at the top of `PACKAGES.txt` (`mac_licences.py`). Settings > Open-source notices shows them. The build stops when a package has no licence text, when Qt brings a module nobody decided on, or when FFmpeg or Qt's virtual keyboard (GPL only) would ship.

Qt's version is fixed in `pyproject.toml` for the Mac. After changing it, run `python packaging/qt_notices.py --mac` and commit the new `QT-THIRD-PARTY.txt`. The other packages are not locked: the list in each app says what that build got.

## Developer ID signing and notarization

On a Mac with a Developer ID Application certificate and its private key installed in Keychain, use the full identity name displayed by `security find-identity -v -p codesigning`. Set `VOXLING_MAC_NOTARY_PROFILE` to the name of an existing Keychain profile configured with `xcrun notarytool store-credentials` to submit the disk image to Apple. This requires Xcode command-line tools and access to Apple's notary service.

```sh
PYTHON=python \
VOXLING_MAC_SIGN_IDENTITY="Developer ID Application: Your Name (TEAMID)" \
VOXLING_MAC_NOTARY_PROFILE="voxling-notary" \
bash packaging/macos/build.sh
```

Setting only `VOXLING_MAC_SIGN_IDENTITY` signs the app and disk image for local verification. With a notary profile, the build waits for Apple to accept the image, staples and verifies the ticket, and computes the checksum of the final image.

[Apple's distribution and notarization guide](https://developer.apple.com/documentation/xcode/packaging-mac-software-for-distribution)
