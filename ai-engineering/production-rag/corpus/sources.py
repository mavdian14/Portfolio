"""The corpus manifest: what is in the corpus, where it came from, and under what licence.

One source of truth. `corpus/fetch.py` reads this and generates both the markdown files and
`ATTRIBUTION.md`, so a document cannot end up in the corpus without its provenance being
recorded alongside it.

**Why real documents rather than synthetic ones.** A retriever evaluated against text its own
author wrote is evaluated against text shaped by the same assumptions as the retriever. Real
documents bring real awkwardness: heading depth that varies within a single file, tables that
interrupt the reading order, clauses that cross-reference each other by number, and vocabulary
that does not match how anyone would ask a question. That is the point.

**Why these particular documents.** They are the ones that answer the operational questions a
supply-chain planner actually asks — how to assess a supplier's financial health, when to hold
stock, how to handle a distressed supplier, what the resilience options are — and every one of
them is redistributable, which a corpus in a public repository has to be.
"""

from __future__ import annotations

from dataclasses import dataclass

#: The standard attribution statement required by the Open Government Licence v3.0.
OGL_ATTRIBUTION = (
    "Contains public sector information licensed under the Open Government Licence v3.0."
)
OGL_NAME = "Open Government Licence v3.0"
OGL_NOTE = (
    "Crown copyright. The OGL permits copying, publishing, distributing, transmitting and "
    "adapting the information, and commercial and non-commercial exploitation, provided the "
    "source is attributed. It is perpetual, worldwide and royalty-free."
)

NIST_NAME = "Not subject to copyright in the United States"
NIST_NOTE = (
    'The publication states its own terms: "This publication may be used by nongovernmental '
    "organizations on a voluntary basis and is not subject to copyright in the United States. "
    'Attribution would, however, be appreciated by NIST."'
)


@dataclass(frozen=True)
class Source:
    name: str
    title: str
    url: str
    publisher: str
    doc_type: str
    licence_name: str
    licence_note: str
    attribution: str
    retrieved: str = "2026-12-01"


def _uk(name: str, title: str, url: str, doc_type: str = "guidance") -> Source:
    return Source(
        name=name,
        title=title,
        url=url,
        publisher="gov.uk",
        doc_type=doc_type,
        licence_name=OGL_NAME,
        licence_note=OGL_NOTE,
        attribution=OGL_ATTRIBUTION,
    )


SOURCES: tuple[Source, ...] = (
    _uk(
        "uk-01-supply-chains-resilience-framework",
        "DBT Supply Chains Resilience Framework",
        "https://www.gov.uk/government/publications/supply-chain-resilience/"
        "dit-supply-chains-resilience-framework",
    ),
    _uk(
        "uk-02-critical-imports-and-supply-chains-strategy",
        "Critical Imports and Supply Chains Strategy",
        "https://www.gov.uk/government/publications/uk-critical-imports-and-supply-chains-strategy/"
        "critical-imports-and-supply-chains-strategy-html-version",
        doc_type="strategy",
    ),
    _uk(
        "uk-03-global-supply-chains-foresight",
        "Global Supply Chains: A Foresight Report on Risk and Resilience",
        "https://www.gov.uk/government/publications/"
        "global-supply-chains-a-foresight-report-on-risk-and-resilience/"
        "global-supply-chains-a-foresight-report-on-risk-and-resilience",
        doc_type="report",
    ),
    _uk(
        "uk-04-sourcing-playbook",
        "The Sourcing Playbook",
        "https://www.gov.uk/government/publications/the-sourcing-and-consultancy-playbooks/"
        "the-sourcing-playbook-html",
        doc_type="playbook",
    ),
    _uk(
        "uk-05-economic-financial-standing-of-suppliers",
        "Assessing and Monitoring the Economic and Financial Standing of Suppliers",
        "https://www.gov.uk/government/publications/the-sourcing-and-consultancy-playbooks/"
        "assessing-and-monitoring-the-economic-and-financial-standing-of-suppliers-"
        "guidance-note-html--2",
    ),
    _uk(
        "uk-06-supply-chain-resilience-against-ransomware",
        "Guidance for Organisations to Build Supply Chain Resilience Against Ransomware",
        "https://www.gov.uk/government/publications/supply-chain-resilience-against-ransomware/"
        "guidance-for-organisations-to-build-supply-chain-resilience-against-ransomware",
    ),
    _uk(
        "uk-07-knowledge-assets-in-procurement",
        "Knowledge Assets in Procurement (Annex D)",
        "https://www.gov.uk/government/publications/knowledge-asset-management-in-government/"
        "knowledge-assets-in-procurement-annex-d",
    ),
)


__all__ = ["OGL_ATTRIBUTION", "SOURCES", "Source"]
