# Releasing Reach

Each release is one GitHub release in this repository with exactly the files `build.ps1` puts in `dist\`: `Reach-Server-Setup-x.y.z.exe`, `Reach-App-Setup-x.y.z.exe`, one `Reach-Addon-<id>-x.y.z.zip` per folder in `addons\`, and `manifest.json`. Installed copies update from the latest release, so publish only what has passed this list.

## Checklist

1. **Version.** Pick the new version (x.y.z, higher than the last release). `.\build.ps1 -Version x.y.z` writes it into `VERSION` and builds.
2. **Outside pieces.** If llama.cpp, Python, the model or a container image changes, update `server/externals.json` (url, size, sha256 from the publisher's own page) or the digests in `server/research/docker-compose.yml` and `server/app/browser_proxy.py`. Never take a checksum from anywhere but the publisher.
3. **Build from a clean clone.** Clone the repository into an empty folder and run `powershell -ExecutionPolicy Bypass -File .\build.ps1` there. Both installers and `manifest.json` must appear in `dist\` with no errors.
4. **Test install.** On a test PC, or into throwaway folders on other ports:
   `Reach-Server-Setup-x.y.z.exe /test /home=<empty folder> /data=<empty folder> /port=18180 [/files=<folder with the model files>] [/user=<name>]` (the password on standard input). It never touches the Start menu, the Apps list, the firewall or Docker. Then start it with `<home>\reach.ps1 start` (REACH_DATA set to the data folder), sign in on `http://localhost:18180`, ask one question, and stop it with `reach.ps1 stop`.
5. **Update path.** With the previous version installed on a test PC, publish nothing yet: run the new server installer with `/update` and check that the Account page shows the new version and "installed", and that a deliberately broken version goes back to the previous one.
6. **Reach App.** Install `Reach-App-Setup-x.y.z.exe` on a test account, sign in to the test server, choose a project folder, ask for a small edit, and undo it.
7. **Scan the tree** before pushing: no keys, passwords, personal names, real network addresses or machine names, and no files that aren't meant to be public (`git ls-files` and a search of the text).
8. **Tag and publish.** Commit, tag `vx.y.z`, push, and create the release with the files from `dist\`. The release notes say which file is which: the server installer for the PC that runs the model, the app for the computers you code on.
9. **After publishing.** Download `manifest.json` from the release and check that its SHA-256 values match the uploaded files (`Get-FileHash`).
