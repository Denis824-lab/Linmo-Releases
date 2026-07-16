from __future__ import annotations

from tools.build_store_package import _msix_version


def test_beta_version_maps_to_msix_revision() -> None:
    assert _msix_version("0.1.0-beta.2") == "0.1.0.2"


def test_stable_version_supersedes_beta_builds() -> None:
    assert _msix_version("0.1.0") == "0.1.0.65535"
