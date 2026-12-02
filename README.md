<p align="center">
  <img src="app/static/images/kaori-logo.svg" alt="KAORI" width="112" />
</p>

<h1 align="center">KAORI Application</h1>
<p align="center"><strong>Knowledge, Automation, Operations, Resilience & Intelligence</strong></p>
<p align="center">Make infrastructure operations clearer with connected context and trustworthy evidence.</p>

<p align="center">
  <a href="https://github.com/OXY7O/KAORI/actions/workflows/quality.yml">
    <img alt="CI" src="https://github.com/OXY7O/KAORI/actions/workflows/quality.yml/badge.svg?branch=main" />
  </a>
  <img alt="Version" src="https://img.shields.io/badge/Version-0.3.0-7C3AED" />
  <img alt="Python" src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&amp;logoColor=white" />
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/License-Apache--2.0-7C3AED" /></a>
</p>

<p align="center">
  <a href="https://app.kaori.cloud">Application</a> ·
  <a href="https://kaori.cloud">Website</a> ·
  <a href="https://docs.kaori.cloud/">Documentation</a>
</p>

## What is KAORI?

KAORI connects infrastructure inventory, relationships, operational evidence, and governed workflows across tools. It helps operators investigate and coordinate work without replacing authoritative systems such as Kubernetes, Prometheus, or object storage.

This repository contains the **authenticated KAORI Application**, not the public KAORI Website.

## What you can do

- **Observe and relate:** Explore infrastructure inventory, health, and cross-domain context.
- **Analyze and report:** Work from committed operational evidence instead of relying exclusively on live provider requests.
- **Integrate providers:** Connect supported monitoring, infrastructure, and automation capabilities through KAORI's integration registry.
- **Govern operations:** Track decisions, approvals, controlled execution, and audit evidence.

## Architecture

**Platform Capabilities:** KAORI connects **Kubernetes**, **Object Storage**, monitoring, **Analytics**, **Reports**, **Intelligence**, and **Governance** through a capability-first platform. The external providers remain authoritative; KAORI correlates committed evidence and operator workflows.

See the [architecture guide](docs/architecture/README.md) for data ownership, service topology, and provider boundaries.

## Quick Start

For an isolated native-first installation review candidate (Linux/WSL, Docker, UID/GID 1000), clone a clean checkout and run:

```bash
./kaori install
```

The guided CLI orchestrates the existing lifecycle, including native init/unseal with independent operator custody, provisioning, schema/admin and web startup. Use `./kaori --help`, `./kaori status` and `./kaori resume` at verified boundaries. This is not the governed server installer and does not replace the existing VS Code development entrypoint until admitted. See [Fresh installation](deploy/server/secret-store/FRESH_INSTALL.md).

The recommended development environment is the **VS Code Dev Container**. Start Docker Desktop (Linux containers), open this repository in VS Code, and choose **Dev Containers: Reopen in Container**. The first-run setup prepares the local development environment.

Press **F5** to start KAORI. If the application displays **Database Setup Required**, set your local `ADMIN_EMAIL` in `.env`, then run this one-time bootstrap command from **Windows PowerShell on the host**:

```bash
docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml run --rm db-bootstrap
```

Refresh the local sign-in page and use the development admin account configured in your private `.env`. Do not use production credentials.

For configuration ownership, required/optional settings and secret delivery, read the [environment configuration guide](docs/operations/environment-configuration.md). The simple development quick start and the [isolated native-first OpenBao fresh lifecycle](deploy/server/secret-store/FRESH_INSTALL.md#native-first-fresh-install-5629-review-candidate) are distinct; the native-first candidate requires isolated UAT and native recovery admission.

For the guided environment selector, use `./kaori setup`. Development remains the default; Staging and Production server qualification require an explicit isolated target and immutable release identity. See [Server deployment](deploy/server/README.md#canonical-environment-selector-5663). Live activation remains separately governed.

For setup details and troubleshooting, see [Development](docs/DEVELOPMENT.md) and [PostgreSQL first run](docs/operations/devcontainer-postgres-first-run.md). For an isolated laptop runtime using a pinned release-candidate image, see [Standalone KAORI example](example/kaori/README.md).

## Integration examples

The [examples directory](example/README.md) contains **disposable, local provider labs** for Prometheus, Alertmanager, MinIO/S3-compatible storage, and Thanos Query. These sample stacks help test connectivity; they are **not** the current integration registry, production topology, or a complete list of supported providers.

For real integration behavior and architecture, follow [KAORI architecture](docs/architecture/README.md).

## Deployment & Release

`VERSION` defines the **current product version line**; it is not proof that a stable release has been published or deployed. Routine commits and merges do **not** deploy production.

Changes enter the reviewed `kaori/staging` source before an intentional release. An intentional stable release requires reviewed change notes, an accepted signed release candidate, **explicit UAT acceptance**, operator authorization, and protected production approval. Stable publication preserves the accepted immutable OCI digest rather than rebuilding the application.

See [Changelog](CHANGELOG.md), [Release lifecycle](docs/releases/README.md), and [Release governance](docs/deployment/RELEASE_GOVERNANCE.md) for versions, release history, and operator procedures.

See [Docker Hub image overview](docs/deployment/DOCKER_HUB_OVERVIEW.md) for container image usage and release boundaries.

## Documentation

See [Development](docs/DEVELOPMENT.md), [Testing](docs/TESTING.md), [Architecture](docs/architecture/README.md), and [Deployment](docs/DEPLOYMENT.md) for detailed operator and contributor guidance.

## Feedback, security & license

Public community feedback and contribution acceptance are **not yet launched**. The [community intake triage contract](docs/engineering/COMMUNITY_INTAKE_TRIAGE.md) describes maintainer preparation; it **does not indicate that GitHub Discussions** or public contribution acceptance are active. See [contribution and delivery standards](docs/engineering/KAORI_DELIVERY_WORKFLOW.md). Report sensitive findings privately via [`SECURITY.md`](SECURITY.md), never public issues.

KAORI-authored software source is licensed under the [Apache License 2.0](LICENSE); see [NOTICE](NOTICE). Product names, trademarks, and brand artwork are excluded from the software license; third-party assets retain their own licenses. Open-source code licensing does not imply access to hosted services, production infrastructure, or support.
