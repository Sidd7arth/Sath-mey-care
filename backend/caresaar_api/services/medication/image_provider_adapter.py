"""Medication search provider interfaces, ABDM stub, OpenFDA adapter, and isolated DEMO catalog."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

import httpx

from caresaar_api.config.settings import Settings
from caresaar_api.schemas.contracts import ImageMatchStatus
from caresaar_api.services.medication.normalizer import (
    canonicalize_formulation,
    canonicalize_ingredient,
    canonicalize_strength,
)


@dataclass(frozen=True)
class MedicationSearchInput:
    name: str
    strength: str | None = None
    formulation: str | None = None


@dataclass(frozen=True)
class RawMedicationMatch:
    name: str
    brand_name: str | None
    generic_name: str | None
    strength: str | None
    formulation: str | None
    source_id: str
    source: str
    source_url: str | None
    retrieved_at_utc: datetime
    raw_payload_hash: str
    image_url: str | None
    match_status: ImageMatchStatus


@dataclass(frozen=True)
class ProviderSearchOutcome:
    candidates: list[RawMedicationMatch]
    provider_status: str  # ok | not_configured | unavailable | demo_mode
    warnings: list[str]
    is_demo: bool = False


class MedicationSearchProvider(Protocol):
    async def search(self, data: MedicationSearchInput) -> ProviderSearchOutcome: ...


def _payload_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]


class AbdmDrugRegistryStubAdapter:
    """ABDM Drug Registry adapter stub returning not_configured until OpenAPI spec & creds exist."""

    async def search(self, data: MedicationSearchInput) -> ProviderSearchOutcome:
        return ProviderSearchOutcome(
            candidates=[],
            provider_status="not_configured",
            warnings=[
                (
                    "ABDM Drug Registry API credentials and OpenAPI spec are not yet configured "
                    "(see RESEARCH.md §1). Upload a pack photo or review details manually."
                )
            ],
            is_demo=False,
        )


class OpenFdaMedicationAdapter:
    """Queries official openFDA drug label API (`api.fda.gov`) for text-attributed reference data."""

    _BASE_URL = "https://api.fda.gov/drug/label.json"

    def __init__(
        self,
        api_key: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        self._api_key = api_key
        self._transport = transport
        self._timeout = timeout_seconds

    async def search(self, data: MedicationSearchInput) -> ProviderSearchOutcome:
        norm_name = canonicalize_ingredient(data.name)
        query = f'openfda.generic_name:"{norm_name}" OR openfda.brand_name:"{data.name.strip()}"'
        params: dict[str, str | int] = {"search": query, "limit": 5}
        if self._api_key:
            params["api_key"] = self._api_key

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                response = await client.get(self._BASE_URL, params=params)
        except httpx.RequestError:
            return ProviderSearchOutcome(
                candidates=[],
                provider_status="unavailable",
                warnings=["Could not reach openFDA medication search endpoint."],
            )

        if response.status_code == 404:
            return ProviderSearchOutcome(
                candidates=[],
                provider_status="ok",
                warnings=["No matching openFDA medication records found."],
            )
        if response.status_code >= 400:
            return ProviderSearchOutcome(
                candidates=[],
                provider_status="unavailable",
                warnings=[f"openFDA search returned HTTP {response.status_code}."],
            )

        raw_text = response.text
        now = datetime.now(UTC)
        payload = response.json()
        results = payload.get("results", [])

        candidates: list[RawMedicationMatch] = []
        req_strength = canonicalize_strength(data.strength)
        req_form = canonicalize_formulation(data.formulation)

        for item in results:
            openfda = item.get("openfda", {})
            brands = openfda.get("brand_name", [])
            generics = openfda.get("generic_name", [])
            routes_or_forms = openfda.get("dosage_form", [])

            brand = brands[0] if brands else None
            generic = generics[0] if generics else None
            form_val = routes_or_forms[0] if routes_or_forms else None
            norm_cand_form = canonicalize_formulation(form_val)

            if req_form and norm_cand_form and req_form != norm_cand_form:
                continue

            status = (
                ImageMatchStatus.VERIFIED_TEXT_MATCH
                if (req_strength and req_form and norm_cand_form == req_form)
                else ImageMatchStatus.CANDIDATE
            )
            candidates.append(
                RawMedicationMatch(
                    name=brand or generic or data.name,
                    brand_name=brand,
                    generic_name=generic,
                    strength=data.strength,
                    formulation=form_val,
                    source_id="openfda_label",
                    source="openFDA Drug Label API",
                    source_url=str(response.url),
                    retrieved_at_utc=now,
                    raw_payload_hash=_payload_hash(raw_text),
                    image_url=None,  # openFDA does not supply Indian pack images
                    match_status=status,
                )
            )

        warnings: list[str] = []
        if not req_strength:
            warnings.append(
                "Medication strength was not specified — verify exact strength before confirming."
            )
        if candidates:
            warnings.append("Reference text matched; product packaging image unavailable.")
        return ProviderSearchOutcome(
            candidates=candidates,
            provider_status="ok",
            warnings=warnings,
        )


# Explicitly isolated DEMO catalog entries (used ONLY when MEDICINE_SEARCH_PROVIDER=DEMO)
_DEMO_ENTRIES: tuple[dict[str, str | None], ...] = (
    {
        "name": "Metformin Hydrochloride",
        "brand_name": "Glycomet",
        "generic_name": "Metformin",
        "strength": "500 mg",
        "formulation": "tablet",
    },
    {
        "name": "Metformin Hydrochloride",
        "brand_name": "Glycomet SR",
        "generic_name": "Metformin",
        "strength": "1000 mg",
        "formulation": "tablet",
    },
    {
        "name": "Paracetamol",
        "brand_name": "Dolo 650",
        "generic_name": "Paracetamol",
        "strength": "650 mg",
        "formulation": "tablet",
    },
    {
        "name": "Paracetamol",
        "brand_name": "Calpol Syrup",
        "generic_name": "Paracetamol",
        "strength": "250 mg",
        "formulation": "syrup",
    },
    {
        "name": "Amlodipine",
        "brand_name": "Amlong",
        "generic_name": "Amlodipine",
        "strength": "5 mg",
        "formulation": "tablet",
    },
)


class DemoMedicationCatalogAdapter:
    """Explicitly labelled DEMO catalog strictly isolated from production registry data."""

    async def search(self, data: MedicationSearchInput) -> ProviderSearchOutcome:
        query_name = canonicalize_ingredient(data.name)
        req_strength = canonicalize_strength(data.strength)
        req_form = canonicalize_formulation(data.formulation)
        now = datetime.now(UTC)

        matches: list[RawMedicationMatch] = []
        for entry in _DEMO_ENTRIES:
            cand_names = {
                canonicalize_ingredient(str(entry["name"] or "")),
                canonicalize_ingredient(str(entry["brand_name"] or "")),
                canonicalize_ingredient(str(entry["generic_name"] or "")),
            }
            if not any(query_name in cn or cn in query_name for cn in cand_names if cn):
                continue

            cand_strength = canonicalize_strength(entry["strength"])
            cand_form = canonicalize_formulation(entry["formulation"])

            if req_strength and cand_strength and req_strength != cand_strength:
                continue
            if req_form and cand_form and req_form != cand_form:
                continue

            matches.append(
                RawMedicationMatch(
                    name=str(entry["brand_name"] or entry["name"]),
                    brand_name=entry["brand_name"],
                    generic_name=entry["generic_name"],
                    strength=entry["strength"],
                    formulation=entry["formulation"],
                    source_id="demo_catalog",
                    source="DEMO Catalog (Dev Fixture Only)",
                    source_url=None,
                    retrieved_at_utc=now,
                    raw_payload_hash=_payload_hash(str(entry)),
                    image_url=None,
                    match_status=ImageMatchStatus.DEMO,
                )
            )

        warnings: list[str] = ["DEMO mode active: results are development fixtures, not ABDM data."]
        if not req_strength and len(matches) > 1:
            warnings.append(
                "Multiple strengths matched because strength was unspecified — do not auto-select."
            )
        if not matches:
            warnings.append("No matching entry in DEMO catalog.")

        return ProviderSearchOutcome(
            candidates=matches,
            provider_status="demo_mode",
            warnings=warnings,
            is_demo=True,
        )


def build_medication_provider(settings: Settings) -> MedicationSearchProvider:
    """Select configured medication enrichment adapter."""
    provider = settings.medicine_search_provider.strip().lower()
    if provider == "abdm":
        return AbdmDrugRegistryStubAdapter()
    if provider == "openfda":
        return OpenFdaMedicationAdapter(api_key=settings.medicine_search_api_key)
    if provider == "demo" and settings.app_env == "development":
        return DemoMedicationCatalogAdapter()
    return AbdmDrugRegistryStubAdapter()
