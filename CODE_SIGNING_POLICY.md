# Code Signing Policy

Free code signing is provided by [SignPath.io](https://signpath.io/), with a certificate issued by the
[SignPath Foundation](https://signpath.org/).

## Project

- **Project:** YomiFlow
- **Repository:** <https://github.com/hoangisreal/YomiFlow>
- **License:** GNU Affero General Public License v3.0 or later ([`LICENSE`](LICENSE)). There is no commercial
  dual-licensing and no proprietary code in the repository.
- **Privacy policy:** [`PRIVACY.md`](PRIVACY.md)

## Team roles

- **Committers and reviewers:** `@hoangisreal` (repository maintainer, MFA enabled).
- **Approvers:** `@hoangisreal` (reviews and approves every release signing request in SignPath).

## Build and signing process

- Every signed Windows release artifact (`YomiFlow_v*_Windows_*_Setup.exe`, `yomiflow-desktop.exe`, and the
  frozen `yomiflow-sidecar.exe`) is built exclusively from tagged commits (`v*`) on official GitHub-hosted
  runners in [`.github/workflows/desktop.yml`](.github/workflows/desktop.yml).
- No artifact built on a developer's local machine is submitted for signing.
- Dependencies are pinned by lockfiles (`uv.lock`, `desktop/pnpm-lock.yaml`, `desktop/app/pnpm-lock.yaml`,
  `desktop/src-tauri/Cargo.lock`), and third-party GitHub Actions are pinned to commit SHAs.
- Unsigned build artifacts are uploaded to the GitHub Actions run first, then submitted to SignPath for
  verification and signing before publishing the GitHub Release alongside `SHA256SUMS.txt`.

## Security issues

Report security vulnerabilities privately following [`SECURITY.md`](SECURITY.md).

---

*Tóm tắt (Tiếng Việt):* Chính sách ký số miễn phí cho bản Windows của YomiFlow qua SignPath.io / SignPath
Foundation. Mọi tệp ký số đều được build công khai từ tag `v*` trên GitHub Actions (`.github/workflows/desktop.yml`),
không ký tệp build từ máy cá nhân. Maintainer `@hoangisreal` duyệt từng yêu cầu ký trước khi phát hành.
