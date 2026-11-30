"""Presenter for enriched medicine candidates, source attribution, and safe fallback."""

from __future__ import annotations

from dataclasses import dataclass, field

from pydantic import ValidationError

from caresaar.core.error.errors import ClientError
from caresaar.core.network.api_client import (
    CaresaarApiClient,
    RemoteMedicationSearchCandidate,
)


@dataclass
class MedicineEnrichmentState:
    provider_status: str = "idle"
    is_demo: bool = False
    warnings: list[str] = field(default_factory=list)
    candidates: list[RemoteMedicationSearchCandidate] = field(default_factory=list)
    error_message: str | None = None


class MedicinesPresenter:
    """Looks up source-labelled medicine candidates while preventing image-only matching."""

    def __init__(self, api: CaresaarApiClient) -> None:
        self._api = api
        self.state = MedicineEnrichmentState()

    def search(
        self,
        name: str,
        strength: str | None = None,
        formulation: str | None = None,
    ) -> MedicineEnrichmentState:
        self.state.error_message = None
        try:
            res = self._api.search_medications(
                name=name,
                strength=strength,
                formulation=formulation,
            )
            self.state = MedicineEnrichmentState(
                provider_status=res.provider_status,
                is_demo=res.is_demo,
                warnings=res.warnings,
                candidates=res.candidates,
            )
        except ClientError as exc:
            self.state = MedicineEnrichmentState(
                provider_status="unavailable",
                error_message=exc.message,
            )
        except ValidationError:
            self.state = MedicineEnrichmentState(
                provider_status="unavailable",
                error_message="The medicine lookup response could not be read.",
            )
        return self.state
