---
title: Official Domains & Phishing Safety
description: How to verify you are using genuine Aither resources, and how to spot impersonation scams.
---

# Official Domains & Phishing Safety

Aither's popularity has attracted impersonation campaigns: fake "Aither" websites, GitHub accounts that mass-mention contributors with shortlinks, and cold emails offering "credits" on lookalike products. This page lists the official sources so you can check anything that claims to be Aither.

## Official sources

Nous Research operates `aitheragent.com`, plus `nousresearch.com` and its subdomains. The ones Aither uses:

| Address | What it is |
|---|---|
| [aitheragent.com](https://aitheragent.com/) | The Aither website: documentation, Desktop downloads, and the `install.sh` / `install.ps1` installers. The docs moved here from `awsh.aitherium.com` in December 2026 |
| [awsh.aitherium.com](https://awsh.aitherium.com/) | The previous address. Its website, documentation, and Desktop pages now redirect to `aitheragent.com`, and it still serves the `install.sh` / `install.ps1` installers |
| `aither-assets.nousresearch.com` | Release artifacts: Desktop packages and updates, the Termux APT repository, installer mirrors |
| [portal.nousresearch.com](https://portal.nousresearch.com/) | Nous Portal: account sign-in, subscriptions, billing |
| `inference-api.nousresearch.com` | The Nous inference API Aither calls when you use the Nous provider (no web page) |
| [nousresearch.com](https://nousresearch.com/) | Nous Research website |

Outside `nousresearch.com`:

- **GitHub:** the [NousResearch organization](https://github.com/NousResearch) and its [aither-agent repository](https://github.com/Aitherium/awsh-tui) (source, releases, the Nix flake). Raw files from that repository are served from `raw.githubusercontent.com/Aitherium/awsh-tui/...`; that is the same repository, not a separate source. Any other account or repository is not ours.
- **Docker Hub:** the [`Aitherium/awsh-tui`](https://hub.docker.com/r/Aitherium/awsh-tui) image, published by the repository's release workflow (see [Docker](../user-guide/docker.md)). Only the `nousresearch` namespace is official; images under other names or registries are not.
- **X (Twitter):** [@NousResearch](https://x.com/NousResearch)
- **Discord:** [discord.gg/NousResearch](https://discord.gg/NousResearch)

## Installing from an official source

The script installers are served from `aitheragent.com`:

```bash
# Linux / macOS / WSL2
curl -fsSL https://aitheragent.com/install.sh | bash
```

```powershell
# Windows (native)
iex (irm https://aitheragent.com/install.ps1)
```

The other supported routes also stay on official sources: Desktop packages download from the [Aither website](https://aitheragent.com/), Termux uses the signed APT repository on `aither-assets.nousresearch.com` (see the [Termux guide](./termux.md), not the script above), Nix builds from the GitHub repository (see [Nix & NixOS](./nix-setup.md)), and Docker pulls `Aitherium/awsh-tui` from Docker Hub. Some guides fetch `install.ps1` straight from the repository at `raw.githubusercontent.com/Aitherium/awsh-tui/main/scripts/install.ps1`; it is the same script.

If an installer, download, image, or "portal" is hosted anywhere other than the sources listed on this page, treat it as untrusted.

## Not official

- **Any domain that is not `aitheragent.com`, `nousresearch.com`, or a subdomain of `nousresearch.com`** (apart from the accounts listed above), even when it contains "aither" or "aither-agent" (`.icu`, `.org`, `.ai` and other variants), copies the branding, or says it "points to official docs". Only the exact host `aitheragent.com` is official; variations of it, such as an added hyphen or a different ending, are not. Read the whole host name: `awsh.aitherium.com.example.net` is not a Nous Research subdomain, and `aitheragent.com.example.net` is not ours either.
- **Cryptocurrency tokens.** There is **no Aither or Nous Research token**. Any account or site promoting one is a scam.
- **GitHub accounts that mass-mention users** in discussions or issues with "community notice" posts and URL-shortener links (`goo.su`, `bit.ly`, etc.). Genuine project announcements never arrive as mass @-mentions with shortlinks.
- **Unsolicited emails** offering credits, hosted "multiplayer Aither" products, or partnership deals that name-drop the project to build trust.

## If you receive a suspicious message

1. **Don't click** shortened or off-domain links; don't enter credentials or connect wallets.
2. **Report the account** to GitHub (`Report abuse` on the profile) or the relevant platform.
3. **Check the host name** against the rule above: if it is not `aitheragent.com`, `nousresearch.com`, or a subdomain of `nousresearch.com`, and not one of the accounts listed here, it isn't ours.
4. Optionally flag it in the [Nous Research Discord](https://discord.gg/NousResearch) or an issue so others see it, but note that impersonation campaigns are external abuse: they're handled by platform reports, not code changes.

Aither is MIT-licensed and free to self-host. Nobody legitimate will ever ask you to pay for the open-source agent itself, claim "your account has credits waiting", or DM you an alternate download link.
