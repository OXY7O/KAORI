"""Pure exact native transition binding; no application runtime dependency."""

import re
from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class Binding:
    project: str
    cluster: str
    operation: str
    installed_source: str
    candidate_source: str
    installed_image: str
    candidate_image: str
    worker_image: str
    provider_image: str
    reviewed_checkpoint_sha256: str


def validate_binding(binding: Binding) -> None:
    if (
        not re.fullmatch(r"kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}", binding.project)
        or any(str(UUID(value)) != value or UUID(value).int == 0 for value in (binding.cluster, binding.operation))
        or not all(re.fullmatch(r"[a-f0-9]{40}", value) for value in (binding.installed_source, binding.candidate_source))
        or binding.installed_source == binding.candidate_source
        or not all(re.fullmatch(r"sha256:[a-f0-9]{64}", value) for value in (
            binding.installed_image, binding.candidate_image, binding.worker_image, binding.provider_image
        ))
        or binding.installed_image == binding.candidate_image
        or not re.fullmatch(r"[a-f0-9]{64}", binding.reviewed_checkpoint_sha256)
    ):
        raise ValueError("invalid transition binding")
