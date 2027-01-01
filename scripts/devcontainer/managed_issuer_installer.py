"""Authorized Development installer-owned service preparation.

This is an internal installation step, not an operator renewal CLI. An
independently signed, exact-source permit is required. It never enables the
managed UI or starts signing; activation and post-start readback are separate.
"""

from __future__ import annotations

import os
import re
import runpy
import stat
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.devcontainer.managed_issuer_host_controller import (  # noqa: E402
    activate_controller_permit,
    controller_activation_ready,
    install_controller_permit,
    read_controller_permit,
    read_existing_host_pin,
    verify_install_permit,
)
from scripts.devcontainer.managed_issuer_host_service import HostService, service_unit  # noqa: E402


def _deny() -> ValueError:
    return ValueError('Managed issuer installation is not qualified; preserve existing state.')


def _owned_directory(path: Path) -> None:
    if path.is_symlink() or not path.is_dir():
        raise _deny()
    info = path.stat()
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise _deny()


def install_unit_definition(directory: Path, project: str, content: str, *, kind: str = 'issuer') -> str:
    """Create only the exact project unit; refuse replacing different bytes."""
    if re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project) is None:
        raise _deny()
    _owned_directory(directory)
    if kind not in ('issuer', 'ssh-evidence', 'native-source-owner', 'native-dns-review'):
        raise _deny()
    name = 'kaori-managed-' + kind + '-' + project[-16:] + '.service'
    expected = content.encode('utf-8')
    if not 0 < len(expected) < 16384:
        raise _deny()
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:

        def read_current() -> bytes:
            filefd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(filefd, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
                    raise _deny()
                return stream.read(16384)

        try:
            if read_current() != expected:
                raise _deny()
            return name
        except FileNotFoundError:
            pass
        with tempfile.NamedTemporaryFile(prefix='.managed-issuer-', dir=directory) as staged:
            staged.write(expected)
            staged.flush()
            os.fchmod(staged.fileno(), 0o600)
            os.fsync(staged.fileno())
            try:
                os.link(Path(staged.name).name, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            except FileExistsError:
                pass
            os.fsync(fd)
        if read_current() != expected:
            raise _deny()
        return name
    finally:
        os.close(fd)


def install_wsl_identity(directory: Path, unit: str, distro: str) -> Path | None:
    if not distro:
        return None
    if (
        re.fullmatch(
            r'kaori-managed-(?:issuer|ssh-evidence|native-source-owner|native-dns-review)-[a-f0-9]{16}\.service', unit
        )
        is None
        or re.fullmatch(r'[A-Za-z0-9_.-]+', distro) is None
    ):
        raise _deny()
    _owned_directory(directory)
    dropin = directory / (unit + '.d')
    dropin.mkdir(mode=0o700, exist_ok=True)
    _owned_directory(dropin)
    name = '10-wsl-identity.conf'
    expected = f'[Service]\nEnvironment=WSL_DISTRO_NAME={distro}\n'.encode()
    fd = os.open(dropin, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:

        def current():
            filefd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(filefd, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
                    raise _deny()
                return stream.read(4096)

        try:
            if current() != expected:
                raise _deny()
            return dropin / name
        except FileNotFoundError:
            pass
        with tempfile.NamedTemporaryFile(prefix='.managed-issuer-wsl-', dir=dropin) as staged:
            staged.write(expected)
            staged.flush()
            os.fchmod(staged.fileno(), 0o600)
            os.fsync(staged.fileno())
            try:
                os.link(Path(staged.name).name, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                os.fsync(fd)
            except FileExistsError:
                pass
        if current() != expected:
            raise _deny()
        return dropin / name
    finally:
        os.close(fd)


def prepare_service(
    raw: bytes,
    *,
    directory: Path,
    project: str,
    source: str,
    root: Path,
    unit_directory: Path,
    qualify,
    reload,
    now: datetime,
) -> str:
    """Verify independent permit, qualify all role namespaces, install unit definition."""
    pin = read_existing_host_pin(directory)
    permit = verify_install_permit(raw, pin, project=project, source=source, now=now)
    if permit.source_sha != source:
        raise _deny()
    # The installer-owned permit is immutable, but does not start the service.
    install_controller_permit(directory, raw, project=project, source=source, now=now)
    if qualify() != 'QUALIFIED':
        raise _deny()
    unit = install_unit_definition(unit_directory, project, service_unit(str(root), sys.executable))
    reload()
    if qualify() != 'QUALIFIED':
        raise _deny()
    return unit


def activate_prepared_service(
    *,
    directory: Path,
    project: str,
    source: str,
    root: Path,
    unit_directory: Path,
    qualify,
    idle,
    start,
    active,
    report,
    now: datetime,
) -> str:
    """Start only after exact health and idle verification, then enable the controller."""
    permit = read_controller_permit(directory, project=project, source=source, now=now)
    unit_name = 'kaori-managed-issuer-' + project[-16:] + '.service'
    unit_dir = unit_directory / unit_name
    if not unit_dir.is_file() or unit_dir.is_symlink():
        raise _deny()
    # Exact previously prepared unit; never overwrite a different definition.
    if install_unit_definition(unit_directory, project, service_unit(str(root), sys.executable)) != unit_name:
        raise _deny()
    if controller_activation_ready(directory, permit):
        if not active(unit_name) or qualify() != 'QUALIFIED':
            raise _deny()
        return unit_name
    if qualify() != 'QUALIFIED' or not idle():
        raise _deny()
    # With no activation marker, the started loop cannot sign or publish status.
    start(unit_name)
    if not active(unit_name) or qualify() != 'QUALIFIED' or not idle():
        raise _deny()
    activate_controller_permit(directory, permit)
    if not controller_activation_ready(directory, permit):
        raise _deny()
    report('IDLE')
    return unit_name


def main() -> int:
    try:
        if sys.argv[1:] not in (['--prepare'], ['--activate'], ['--activate-issuer-only']) or os.name != 'posix':
            raise _deny()
        raw = sys.stdin.buffer.read(16385) if sys.argv[1] == '--prepare' else b''
        if sys.argv[1] == '--prepare' and not 0 < len(raw) <= 16384:
            raise _deny()
        portable = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
        _, _, identity, source = portable['preflight']()
        project = 'kaori-dev-fresh-vscode-' + identity[:16]
        directory = Path.home() / '.kaori-deployment-signers' / identity
        if sys.argv[1] == '--prepare':
            verify_install_permit(
                raw, read_existing_host_pin(directory), project=project, source=source, now=datetime.now(UTC)
            )
        else:
            read_controller_permit(directory, project=project, source=source, now=datetime.now(UTC))
        unit_directory = Path.home() / '.config' / 'systemd' / 'user'
        for parent in (Path.home() / '.config', Path.home() / '.config' / 'systemd', unit_directory):
            parent.mkdir(mode=0o700, exist_ok=True)
            _owned_directory(parent)

        def reload():
            result = subprocess.run(
                ['systemctl', '--user', 'daemon-reload'],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20,
            )
            if result.returncode:
                raise _deny()

        unit_name = 'kaori-managed-issuer-' + project[-16:] + '.service'
        if install_wsl_identity(unit_directory, unit_name, os.environ.get('WSL_DISTRO_NAME', '')):
            reload()

        if sys.argv[1] in ('--activate', '--activate-issuer-only'):

            def start(unit):
                result = subprocess.run(
                    ['systemctl', '--user', 'enable', '--now', unit],
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                )
                if result.returncode:
                    raise _deny()

            def active(unit):
                result = subprocess.run(
                    ['systemctl', '--user', 'is-active', '--quiet', unit],
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                )
                return result.returncode == 0

            service = HostService()
            activate_prepared_service(
                directory=directory,
                project=project,
                source=source,
                root=ROOT,
                unit_directory=unit_directory,
                qualify=service.qualify,
                idle=service.prepared_idle,
                start=start,
                active=active,
                report=service.report_status,
                now=datetime.now(UTC),
            )
            print(
                'MANAGED_ISSUER_INSTALLER_SERVICE=ACTIVE; protected UI status available; no request issued', flush=True
            )
            if sys.argv[1] == '--activate-issuer-only':
                return 0
            # Legacy combined invocation only; canonical orchestrators use independent phases.
            # Existing exact managed SSH installations rebind under this
            # authorized installer upgrade, never another native root recovery.
            try:
                from scripts.devcontainer.managed_ssh_evidence_deployment import rebind_existing_after_issuer_upgrade

                if rebind_existing_after_issuer_upgrade(service) is not None:
                    print('MANAGED_SSH_SOURCE_REBIND=PASS; existing identities preserved; no proof request')
            except Exception:
                print('MANAGED_SSH_SOURCE_REBIND=ATTENTION; SSH evidence remains held, no native recovery attempted')
            return 0
        prepare_service(
            raw,
            directory=directory,
            project=project,
            source=source,
            root=ROOT,
            unit_directory=unit_directory,
            qualify=lambda: HostService().qualify(),
            reload=reload,
            now=datetime.now(UTC),
        )
        print('MANAGED_ISSUER_INSTALLER_SERVICE=PREPARED; UI disabled; no service started')
        return 0
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
        print('MANAGED_ISSUER_INSTALLER_SERVICE=REFUSED; preserve target', file=sys.stderr)
        return 1


def prepare_managed_native_key_review_selection(host, **ports):
    """Read-only native installer preparation; no signed selection or key request."""
    from scripts.devcontainer.managed_native_owner_host_review import prepare_public_five_key_source_selection

    return prepare_public_five_key_source_selection(host, **ports)


def publish_managed_native_key_review_selection(
    host, review, *, read_approval, legacy_subject_ref=None, read_legacy_subject_approval=None, **ports
):
    """Sign exact public source evidence, then publish the separate dual-review offer."""
    from scripts.devcontainer import managed_native_owner_host_review as managed

    wire = managed.issue_public_five_key_source_selection(host, review, read_approval=read_approval, **ports)

    def read_selection():
        current = managed.read_committed_five_key_source_selection(
            host, review, read_approval=read_approval, clock=ports['clock']
        )
        if current != wire:
            raise ValueError('Committed native five-key selection changed')
        return current

    return managed.prepare_selected_five_key_review(
        host,
        read_selection=read_selection,
        read_scope=ports['read_scope'],
        read_assets=ports['read_assets'],
        read_binding=ports['read_binding'],
        clock=ports['clock'],
        parallel_bindings=ports.get('parallel_bindings', False),
        **(
            {'legacy_subject_ref': legacy_subject_ref, 'read_legacy_subject_approval': read_legacy_subject_approval}
            if legacy_subject_ref is not None or read_legacy_subject_approval is not None
            else {}
        ),
    )


def prepare_managed_native_key_review(
    host, *, read_selection, read_scope, read_assets, read_binding, clock, parallel_bindings=False
):
    """Installed owner's public-only five-key review preparation.

    The protected installer supplies its already authenticated native selection
    and native binding readers, not App-provided fingerprints or an approval.
    The owner service independently re-reads the current deployment and VMware
    selection before the public mailbox is touched. No root/key/grant access.
    """
    from scripts.devcontainer.managed_native_owner_host_review import prepare_selected_five_key_review

    return prepare_selected_five_key_review(
        host,
        read_selection=read_selection,
        read_scope=read_scope,
        read_assets=read_assets,
        read_binding=read_binding,
        clock=clock,
        parallel_bindings=parallel_bindings,
    )


def prepare_registered_native_source_receipts(
    host, *, read_assets, read_binding, read_network_authority, read_excluded_keys, clock
):
    """Produce exact signed receipts through protected stock installer jobs.

    Input ports belong to the independently installed source owner. Publication
    of the resulting public receipt cohort uses the existing separate approval.
    No native admin, host grant or runtime admission is created here.
    """
    from scripts.devcontainer import managed_native_owner_registration as registration
    from scripts.devcontainer import native_source_receipt_producer_job as producer

    selected = registration.read_registered_native_owner(host, now=clock())
    if selected is None:
        raise _deny()
    receipts = {}
    with registration.NativeProviderMetadataReaders(host, selected, clock) as readers:
        for purpose in sorted(registration.PURPOSES):
            if selected.catalog['sources'][purpose]['state'] == 'registered':
                receipts[purpose] = producer.invoke_registered_source_receipt_producer(
                    host,
                    selected,
                    purpose,
                    readers=readers,
                    read_assets=read_assets,
                    read_binding=read_binding,
                    read_network_authority=read_network_authority,
                    read_excluded_keys=read_excluded_keys,
                    clock=clock,
                )
        registration.source_batch_approval(selected, receipts, now=clock())
        readers.current()
    return receipts


def prepare_registered_native_owner_sources(host, receipts, *, read_approval, clock):
    """Installer's single exact source-preparation batch, not service activation."""
    from scripts.devcontainer.managed_native_owner_registration import prepare_registered_source_batch

    return prepare_registered_source_batch(host, receipts, read_approval=read_approval, clock=clock)


def prepare_registered_native_dns_review_unit(host, *, root, unit_directory, reload, clock):
    """Prepare dedicated review-only unit, never the package/owner service."""
    from scripts.devcontainer.managed_issuer_host_service import native_dns_review_service_unit
    from scripts.devcontainer.managed_native_owner_registration import read_registered_native_owner
    from scripts.devcontainer.native_dns_review_controller import review_activation_fingerprint

    selected = read_registered_native_owner(host, now=clock())
    if selected is None:
        raise _deny()
    content = native_dns_review_service_unit(str(root), sys.executable)
    fingerprint = review_activation_fingerprint(host, selected, content, now=clock())
    unit = install_unit_definition(unit_directory, host.permit.project, content, kind='native-dns-review')
    install_wsl_identity(unit_directory, unit, os.getenv('WSL_DISTRO_NAME', ''))
    reload()
    if review_activation_fingerprint(host, selected, content, now=clock()) != fingerprint:
        raise _deny()
    return dict(
        unit=unit,
        activation_fingerprint=fingerprint,
        execution_authorized=False,
        mutation_authorized=False,
        package_activation_authorized=False,
    )


def activate_registered_native_dns_review_unit(host, *, root, unit_directory, read_approval, start, active, clock):
    """Explicit installer startup approval solely for public DNS review/delivery."""
    from scripts.devcontainer.managed_issuer_host_service import native_dns_review_service_unit
    from scripts.devcontainer.native_dns_review_controller import activate_review_controller

    content = native_dns_review_service_unit(str(root), sys.executable)
    unit = 'kaori-managed-native-dns-review-' + host.permit.project[-16:] + '.service'
    if not (unit_directory / unit).is_file() or (unit_directory / unit).is_symlink():
        raise _deny()
    if install_unit_definition(unit_directory, host.permit.project, content, kind='native-dns-review') != unit:
        raise _deny()
    activate_review_controller(
        host, content, read_approval=read_approval, start=lambda: start(unit), active=lambda: active(unit), clock=clock
    )
    return unit


def prepare_registered_native_dns_policy_review(host, *, clock):
    """Explicit installer public review after existing source enrollment, not activation."""
    from scripts.devcontainer.managed_native_owner_registration import read_registered_native_owner
    from scripts.devcontainer.native_dns_policy_stock_review import prepare_registered_dns_policy_input_review

    selected = read_registered_native_owner(host, now=clock())
    if selected is None:
        raise _deny()
    return prepare_registered_dns_policy_input_review(host, selected, clock=clock)


def complete_registered_native_dns_policy_review(host, *, offer_fingerprint, clock):
    """Complete only exact independently approved DNS policy before owner activation."""
    from scripts.devcontainer.managed_native_owner_registration import read_registered_native_owner
    from scripts.devcontainer.native_dns_policy_stock_review import complete_registered_dns_policy_review

    selected = read_registered_native_owner(host, now=clock())
    if selected is None:
        raise _deny()
    return complete_registered_dns_policy_review(host, selected, offer_fingerprint=offer_fingerprint, clock=clock)


def prepare_registered_native_owner_unit(host, *, root, unit_directory, reload, clock):
    """Installer-only preparation; no registration, service start or runtime authority."""
    from scripts.devcontainer.managed_issuer_host_service import native_source_service_unit
    from scripts.devcontainer.managed_native_owner_registration import qualify_readers, read_registered_native_owner

    selected = read_registered_native_owner(host, now=clock())
    if selected is None:
        raise _deny()
    qualify_readers(host, selected, clock=clock)
    content = native_source_service_unit(str(root), sys.executable)
    unit = install_unit_definition(unit_directory, host.permit.project, content, kind='native-source-owner')
    install_wsl_identity(unit_directory, unit, os.getenv('WSL_DISTRO_NAME', ''))
    reload()
    if read_registered_native_owner(host, now=clock()) != selected:
        raise _deny()
    return unit


def activate_registered_native_owner_unit(host, *, root, unit_directory, read_approval, start, active, clock):
    """Start the fixed independent owner controller only after separate exact approval."""
    from scripts.devcontainer.managed_issuer_host_service import native_source_service_unit
    from scripts.devcontainer.managed_native_owner_registration import activate_registered_controller

    content = native_source_service_unit(str(root), sys.executable)
    unit = 'kaori-managed-native-source-owner-' + host.permit.project[-16:] + '.service'
    if not (unit_directory / unit).is_file() or (unit_directory / unit).is_symlink():
        raise _deny()
    if install_unit_definition(unit_directory, host.permit.project, content, kind='native-source-owner') != unit:
        raise _deny()
    activate_registered_controller(
        host, content, read_approval=read_approval, start=lambda: start(unit), active=lambda: active(unit), clock=clock
    )
    return unit


def prepare_managed_native_key_review_approval(host, **ports):
    """Read-only preparation of exact current dual approval for native lifecycle."""
    from scripts.devcontainer.managed_native_owner_host_review import prepare_managed_approved_five_key_review

    return prepare_managed_approved_five_key_review(host, **ports)


def execute_managed_native_key_review_approval(host, *, private_ui_factory, **ports):
    """Installer-only fixed private ceremony; an actual protected UI factory is mandatory."""
    from scripts.devcontainer.native_five_key_installer_dispatch import invoke_stock_five_key_installer

    return invoke_stock_five_key_installer(host, private_ui_factory=private_ui_factory, **ports)


def execute_existing_development_five_key_review(host, *, tls, **ports):
    """Distinct installed one-time legacy custody path; current dual review still required."""
    from scripts.devcontainer.native_existing_development_installer import run_existing_development_approved_installer

    return run_existing_development_approved_installer(host, tls=tls, **ports)


if __name__ == '__main__':
    raise SystemExit(main())
