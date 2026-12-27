"""Build the study-notes source library in ``data/sources/``.

Fetches candidate official / openly-licensed sources ONE AT A TIME with a
pause, respects ``robots.txt`` (a ``Disallow: /`` for our user agent or
``*`` stops that host), and records for every source:

- title, URL, access date, publisher
- licence text found on the page (or "not found")
- decision: ``allowed`` / ``restricted`` / ``skipped`` / ``not-found``
- reason

Allowed: FPSC, Constitution of Pakistan (pakistancode/na.gov.pk),
Economic Survey of Pakistan, PID and ministry releases, UN and World
Bank documents, openly licensed books (CC BY, public domain, OpenStax).
Restricted: CC BY-SA, CC BY-NC, share-alike or non-commercial licences —
they are recorded but not used for drafts.
Skipped: prep sites, academy notes, paid/pirated books, Scribd, LibGen,
forums, anything behind a login.

Output (all under gitignored ``data/sources/``):

- ``library.jsonl``  — one JSON record per candidate source
- ``raw/<id>.txt``   — fetched page text (HTML stripped, capped)

Resumable: sources already present in ``library.jsonl`` are skipped
unless ``--refresh`` is passed. ``--subject`` narrows the run.

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/build_source_library.py --dry-run
    backend/.venv/Scripts/python.exe backend/scripts/build_source_library.py
    backend/.venv/Scripts/python.exe backend/scripts/build_source_library.py --subject "Pakistan Affairs"
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from scripts.pipeline_lib import record_progress, utcnow_iso  # noqa: E402

SOURCES_DIR = REPO_ROOT / "data" / "sources"
RAW_DIR = SOURCES_DIR / "raw"
LIBRARY_PATH = SOURCES_DIR / "library.jsonl"

USER_AGENT = "CSSRehbarBot/1.0 (+personal study library; contact: local)"
REQUEST_PAUSE_SECONDS = 4.0
MAX_TEXT_BYTES = 400_000
FETCH_MAX_BYTES = 8_000_000  # hard cap on any single download (PDFs included)
FETCH_TIMEOUT = 30

# Verified per-book licences, checked 2026-12-20 directly on each OpenStax
# book page's own ``"license"`` metadata (NOT the site-wide footer, which
# claims NC-SA for all books "except where otherwise noted").
VERIFIED_LICENCES = {
    "openstax-biology": {
        "licence": "CC BY-NC-SA 4.0",
        "licenceUrl": "https://openstax.org/books/biology-2e",
        "checked": "2026-12-20",
        "commercialUse": "no",
        "shareAlike": "yes",
    },
    "openstax-chemistry": {
        "licence": "CC BY-NC-SA 4.0",
        "licenceUrl": "https://openstax.org/books/chemistry-2e",
        "checked": "2026-12-20",
        "commercialUse": "no",
        "shareAlike": "yes",
    },
    "openstax-physics": {
        "licence": "CC BY-NC-SA 4.0",
        "licenceUrl": "https://openstax.org/books/university-physics-volume-1",
        "checked": "2026-12-20",
        "commercialUse": "no",
        "shareAlike": "yes",
    },
    "openstax-astronomy": {
        "licence": "CC BY-NC-SA 4.0",
        "licenceUrl": "https://openstax.org/books/astronomy-2e",
        "checked": "2026-12-20",
        "commercialUse": "no",
        "shareAlike": "yes",
    },
    "openstax-microbiology": {
        "licence": "CC BY-NC-SA 4.0",
        "licenceUrl": "https://openstax.org/books/microbiology",
        "checked": "2026-12-20",
        "commercialUse": "no",
        "shareAlike": "yes",
    },
    "openstax-psychology": {
        "licence": "CC BY-NC-SA 4.0",
        "licenceUrl": "https://openstax.org/books/psychology-2e",
        "checked": "2026-12-20",
        "commercialUse": "no",
        "shareAlike": "yes",
    },
    "openstax-macroeconomics": {
        "licence": "CC BY-NC-SA 4.0",
        "licenceUrl": "https://openstax.org/books/principles-economics-3e",
        "checked": "2026-12-20",
        "commercialUse": "no",
        "shareAlike": "yes",
    },
    # CC BY 4.0 — the book's own metadata says BY, not NC-SA. The page also
    # mentions NC-SA elsewhere (other books / footer); that must NOT
    # downgrade this book.
    "openstax-precalculus": {
        "licence": "CC BY 4.0",
        "licenceUrl": "https://openstax.org/books/precalculus",
        "checked": "2026-12-20",
        "commercialUse": "yes",
        "shareAlike": "no",
    },
    "openstax-statistics": {
        "licence": "CC BY 4.0",
        "licenceUrl": "https://openstax.org/books/introductory-statistics",
        "checked": "2026-12-20",
        "commercialUse": "yes",
        "shareAlike": "no",
    },
    # NASA media usage guidelines (nasa.gov/nasa-brand-center/images-and-
    # media/, checked 2026-12-20): "NASA content ... generally are not
    # subject to copyright in the United States. You may use this material
    # for educational or informational purposes." The solar-system page
    # embeds third-party image credits containing "CC BY-NC" — a page-text
    # sniff false positive that must not downgrade the NASA source.
    "gsa-nasa-solar-system": {
        "licence": "NASA media usage guidelines (US Gov work)",
        "licenceUrl": "https://www.nasa.gov/nasa-brand-center/images-and-media/",
        "checked": "2026-12-20",
        "commercialUse": "unknown",
        "shareAlike": "unknown",
    },
    "gsa-nasa-earth": {
        "licence": "NASA media usage guidelines (US Gov work)",
        "licenceUrl": "https://www.nasa.gov/nasa-brand-center/images-and-media/",
        "checked": "2026-12-20",
        "commercialUse": "unknown",
        "shareAlike": "unknown",
    },
}

# Sources that must NEVER feed lessons, MCQ evidence or embeddings —
# religious content is scholar-verified only (owner decision 2026-12-21).
BLOCKED_SOURCE_IDS = frozenset({
    "is-koran-sale",
    "is-sbe-sacred-books",
    "is-buddhism-rhys-davids",
    "is-annals-early-caliphate",
    "is-bible-kjv",
})

# Records may feed additional subjects via ``extraSubjects`` (declared,
# verified coverage only). Applied on top of any candidate field so it
# survives ``--refresh`` rebuilds.
EXTRA_SUBJECT_OVERRIDES = {
    # Dated official documents also usable for Current Affairs papers.
    "pa-pes-overview": ["Current Affairs"],
    "pa-pes-fiscal": ["Current Affairs"],
    "pa-pes-trade": ["Current Affairs"],
    "pa-pes-energy": ["Current Affairs"],
    "pa-pes-population": ["Current Affairs"],
    "pa-pes-education": ["Current Affairs"],
    "pa-imf-2024": ["Current Affairs"],
    "pa-un-unga-afghanistan": ["Current Affairs"],
}

# Optional candidate keys copied verbatim into the library record (used for
# archive.org captures: the snapshot timestamp is part of the citation).
_OPTIONAL_FIELDS = (
    "archiveTimestamp",
    "archiveOriginalUrl",
    "scheme",
    "year",
    "tier",
    "pubYear",
    "extraSubjects",
    "noLessonExcerpts",
)

# Maps a canonical licence name to (commercial_use, share_alike).
_LICENCE_FLAGS = {
    "CC BY 4.0": ("yes", "no"),
    "CC BY": ("yes", "no"),
    "CC BY-SA 4.0": ("yes", "yes"),
    "CC BY-NC 4.0": ("no", "no"),
    "CC BY-NC-SA 4.0": ("no", "yes"),
    "CC BY-ND 4.0": ("yes", "no"),
    "public domain": ("yes", "no"),
    "OGL": ("yes", "no"),
}

_CC_URL_TO_LICENCE = {
    "by/4.0": "CC BY 4.0",
    "by-sa/4.0": "CC BY-SA 4.0",
    "by-nc/4.0": "CC BY-NC 4.0",
    "by-nc-sa/4.0": "CC BY-NC-SA 4.0",
    "by-nd/4.0": "CC BY-ND 4.0",
}

# ---------------------------------------------------------------------------
# Candidate sources. ``licence_hint`` is what we expect; the fetcher still
# records the licence text actually found on the page.
# decision_hint: allowed | restricted | skipped  (not-found is set by fetch)
# ---------------------------------------------------------------------------

CANDIDATES: list[dict] = [
    # ---- Pakistan Affairs -------------------------------------------------
    {
        "id": "pk-constitution",
        "subject": "Pakistan Affairs",
        "title": "Constitution of the Islamic Republic of Pakistan",
        "url": "https://na.gov.pk/uploads/documents/67b5658558e94_594.pdf",
        "publisher": "National Assembly of Pakistan",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official constitution PDF (Ninth Edition, 5 Dec 2024) on na.gov.pk.",
    },
    {
        "id": "pk-constitution-na",
        "subject": "Pakistan Affairs",
        "title": "Constitution of Pakistan (Pakistan Code portal copy)",
        "url": "https://pakistancode.gov.pk/english/UY2FqaJw1-apaUY2Fqa-apaUY2Fvbpw%3D-sg-",
        "publisher": "National Assembly of Pakistan",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official constitution PDF on na.gov.pk.",
    },
    {
        "id": "pk-fpsc-syllabus",
        "subject": "Pakistan Affairs",
        "title": "FPSC Revised Syllabi for CSS CE-2016 and onwards",
        "url": "https://www.fpsc.gov.pk/uploads/syllabus/1767002683737_Syllabus-for-CE-2016-and-onwards.pdf",
        "publisher": "Federal Public Service Commission",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official syllabus already used for topic extraction.",
        # The syllabus lists topic titles and recommended readings — its
        # text self-matches every topic's keywords but is not lesson
        # content, so it must never feed lesson excerpts.
        "noLessonExcerpts": True,
    },
    # ---- Pakistan Affairs: official publications (Phase B continuation) ---
    {
        "id": "pa-pes-overview",
        "subject": "Pakistan Affairs",
        "title": "Pakistan Economic Survey 2025-26 — Overview of the Economy",
        "url": "https://www.finance.gov.pk/survey/chapter_26/Overview%20of%20the%20economy_26.pdf",
        "publisher": "Finance Division, Government of Pakistan",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official annual economic survey; macro overview for economic conditions.",
        "pubYear": 2025,
    },
    {
        "id": "pa-pes-fiscal",
        "subject": "Pakistan Affairs",
        "title": "Pakistan Economic Survey 2025-26 — Fiscal Development",
        "url": "https://www.finance.gov.pk/survey/chapter_26/4_Fiscal%20Development.pdf",
        "publisher": "Finance Division, Government of Pakistan",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official annual economic survey; fiscal/budget chapter.",
        "pubYear": 2025,
    },
    {
        "id": "pa-pes-trade",
        "subject": "Pakistan Affairs",
        "title": "Pakistan Economic Survey 2025-26 — Trade and Payments",
        "url": "https://www.finance.gov.pk/survey/chapter_26/8_Trade%20and%20Payments.pdf",
        "publisher": "Finance Division, Government of Pakistan",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official annual economic survey; external sector chapter.",
        "pubYear": 2025,
    },
    {
        "id": "pa-pes-energy",
        "subject": "Pakistan Affairs",
        "title": "Pakistan Economic Survey 2025-26 — Energy",
        "url": "https://www.finance.gov.pk/survey/chapter_26/14_Energy.pdf",
        "publisher": "Finance Division, Government of Pakistan",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official annual economic survey; energy chapter for energy problems.",
        "pubYear": 2025,
    },
    {
        "id": "pa-pes-population",
        "subject": "Pakistan Affairs",
        "title": "Pakistan Economic Survey 2025-26 — Population, Labour Force and Employment",
        "url": "https://www.finance.gov.pk/survey/chapter_26/12_Population.pdf",
        "publisher": "Finance Division, Government of Pakistan",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official annual economic survey; demography/labour chapter.",
        "pubYear": 2025,
    },
    {
        "id": "pa-pes-education",
        "subject": "Pakistan Affairs",
        "title": "Pakistan Economic Survey 2025-26 — Education",
        "url": "https://www.finance.gov.pk/survey/chapter_26/10_Education.pdf",
        "publisher": "Finance Division, Government of Pakistan",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official annual economic survey; education chapter for social problems.",
        "pubYear": 2025,
    },
    {
        "id": "pa-imf-2024",
        "subject": "Pakistan Affairs",
        "title": "IMF Country Report 24/310 — Pakistan 2024 Article IV Consultation",
        "url": "https://www.imf.org/-/media/files/publications/cr/2024/english/1pakea2024003-print-pdf.pdf",
        "publisher": "International Monetary Fund",
        "licence_hint": "IMF copyright; publications free to download and quote with attribution",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official IMF staff report; economy, reforms, poverty, security context.",
        "pubYear": 2024,
    },
    {
        "id": "pa-nsp-2022",
        "subject": "Pakistan Affairs",
        "title": "National Security Policy of Pakistan 2022-2026",
        "url": "https://pkcert.gov.pk/uploads/2023/06/2022-National-Security-Policy-NSD.pdf",
        "publisher": "National Security Division, Government of Pakistan",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official NSP covering national cohesion, defence, internal security, foreign policy.",
        "pubYear": 2022,
    },
    {
        "id": "pa-nisp-2018",
        "subject": "Pakistan Affairs",
        "title": "National Internal Security Policy 2018-2023",
        "url": "https://nacta.gov.pk/wp-content/uploads/2023/02/NationalInternalSecurityPolicy2018-2023.pdf",
        "publisher": "NACTA / Ministry of Interior",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official internal-security policy; terrorism/extremism, war on terror.",
        "pubYear": 2018,
    },
    {
        "id": "pa-nisp-2014",
        "subject": "Pakistan Affairs",
        "title": "National Internal Security Policy 2014-2018",
        "url": "https://nacta.gov.pk/wp-content/uploads/2017/08/National-Internal-Security-Policy-2014.pdf",
        "publisher": "NACTA / Ministry of Interior",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official internal-security policy post-APS; NAP context.",
        "pubYear": 2014,
    },
    {
        "id": "pa-nacta-act",
        "subject": "Pakistan Affairs",
        "title": "National Counter Terrorism Authority Act, 2013",
        "url": "https://nacta.gov.pk/wp-content/uploads/2017/09/NACTA-Act.pdf",
        "publisher": "NACTA / Ministry of Interior",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official act; counter-terrorism institutional framework.",
        "pubYear": 2013,
    },
    {
        "id": "pa-npve-2024",
        "subject": "Pakistan Affairs",
        "title": "National Policy on Prevention of Violent Extremism",
        "url": "https://www.nacta.gov.pk/wp-content/uploads/2025/02/National-Prevention-of-Violent-Extremism-Policy.pdf",
        "publisher": "NACTA / Ministry of Interior",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official PVE policy; extremism and social cohesion.",
        "pubYear": 2024,
    },
    {
        "id": "pa-pbs-census-2017",
        "subject": "Pakistan Affairs",
        "title": "Final Results of 6th Population & Housing Census-2017 (Pakistan)",
        "url": "https://www.pbs.gov.pk/wp-content/uploads/2020/07/national.pdf",
        "publisher": "Pakistan Bureau of Statistics",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official census tables; land and people / demography.",
        "pubYear": 2017,
    },
    {
        "id": "pa-mofa-foreign-policy",
        "subject": "Pakistan Affairs",
        "title": "Foreign Policy — Ministry of Foreign Affairs",
        "url": "https://mofa.gov.pk/foreign-policy",
        "publisher": "Ministry of Foreign Affairs, Pakistan",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official foreign-policy guiding principles page.",
    },
    {
        "id": "pa-mofa-kashmir",
        "subject": "Pakistan Affairs",
        "title": "Kashmir — Ministry of Foreign Affairs",
        "url": "https://mofa.gov.pk/kashmir",
        "publisher": "Ministry of Foreign Affairs, Pakistan",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official MOFA Kashmir page; Kashmir issue.",
    },
    {
        "id": "pa-un-unga-afghanistan",
        "subject": "Pakistan Affairs",
        "title": "Report of the Secretary-General: The situation in Afghanistan (A/81/363-S/2026/724)",
        "url": "https://unama.unmissions.org/sites/default/files/2026-09/The%20situation%20in%20Afghanistan%20and%20its%20implications%20for%20international%20peace%20and%20security.pdf",
        "publisher": "United Nations / UNAMA",
        "licence_hint": "UN official document",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "UN report; Afghanistan war, cross-border hostilities with Pakistan.",
        "pubYear": 2026,
    },
    {
        "id": "pa-sco-charter",
        "subject": "Pakistan Affairs",
        "title": "Charter of the Shanghai Cooperation Organization",
        "url": "https://treaties.un.org/doc/Publication/UNTS/Volume%202896/Part/volume-2896-I-50517.pdf",
        "publisher": "United Nations Treaty Series",
        "licence_hint": "UN Treaty Series publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official treaty text; SCO membership/cooperation.",
        "pubYear": 2002,
    },
    # ---- Islamic Studies: public-domain primary texts & histories --------
    # Scholar-review note: these are historical/primary texts, not fatwas.
    # Topics on contemporary rulings still need the scholar brief.
    {
        "id": "is-koran-sale",
        "subject": "Islamic Studies / Ethics",
        "title": "The Koran (Al-Qur'an) — George Sale translation",
        "url": "https://www.gutenberg.org/cache/epub/7440/pg7440.txt",
        "publisher": "Project Gutenberg (trans. George Sale, 1734)",
        "licence_hint": "public domain",
        "decision_hint": "allowed",
        "reason_hint": "Public-domain Quran translation with preliminary discourse on Islam and Mohammed.",
        "pubYear": 1734,
    },
    {
        "id": "is-sbe-sacred-books",
        "subject": "Islamic Studies / Ethics",
        "title": "Sacred Books of the East (Max Müller ed.) — Vedic, Zend, Dhammapada, Upanishads, Koran selections",
        "url": "https://www.gutenberg.org/files/12894/12894-0.txt",
        "publisher": "Project Gutenberg / Oxford University Press",
        "licence_hint": "public domain",
        "decision_hint": "allowed",
        "reason_hint": "Public-domain sacred texts of Hinduism, Buddhism, Zoroastrianism and Islam selections.",
        "pubYear": 1900,
    },
    {
        "id": "is-buddhism-rhys-davids",
        "subject": "Islamic Studies / Ethics",
        "title": "Buddhism: Its History and Literature — T. W. Rhys Davids",
        "url": "https://archive.org/download/in.ernet.dli.2015.279742/2015.279742.Buddhism-Its_djvu.txt",
        "publisher": "T. W. Rhys Davids (Internet Archive / DLI scan)",
        "licence_hint": "public domain (author d. 1922; Library of Congress PD)",
        "decision_hint": "allowed",
        "reason_hint": "Public-domain scholarly history of Buddhism.",
        "pubYear": 1896,
    },
    {
        "id": "is-annals-early-caliphate",
        "subject": "Islamic Studies / Ethics",
        "title": "Annals of the Early Caliphate — Sir William Muir",
        "url": "https://www.gutenberg.org/files/72386/72386-0.txt",
        "publisher": "Project Gutenberg (orig. Oriental Press, 1883)",
        "licence_hint": "public domain",
        "decision_hint": "allowed",
        "reason_hint": "Public-domain history of early Islamic civilisation and caliphates.",
        "pubYear": 1883,
    },
    {
        "id": "is-bible-kjv",
        "subject": "Islamic Studies / Ethics",
        "title": "The Bible, King James Version",
        "url": "https://www.gutenberg.org/files/10/10-0.txt",
        "publisher": "Project Gutenberg",
        "licence_hint": "public domain",
        "decision_hint": "allowed",
        "reason_hint": "Public-domain Bible; Jewish and Christian historical background.",
        "pubYear": 1769,
    },
    # ---- English Literature: public-domain set texts ----------------------
    {
        "id": "lit-gutenberg-hardy",
        "subject": "English Literature",
        "title": "Far from the Madding Crowd — Thomas Hardy (Gutenberg #107)",
        "url": "https://www.gutenberg.org/files/107/107-0.txt",
        "publisher": "Project Gutenberg",
        "licence_hint": "public domain",
        "decision_hint": "allowed",
        "reason_hint": "Public-domain Hardy novel; CSS novel text.",
        "pubYear": 1874,
    },
    {
        "id": "lit-gutenberg-wordsworth",
        "subject": "English Literature",
        "title": "Wordsworth's Poetical Works, vol. 1 — W. Knight ed. (Gutenberg #10219)",
        "url": "https://www.gutenberg.org/files/10219/10219-0.txt",
        "publisher": "Project Gutenberg",
        "licence_hint": "public domain",
        "decision_hint": "allowed",
        "reason_hint": "Public-domain Wordsworth poems incl. Resolution and Independence.",
        "pubYear": 1896,
    },
    # ---- GSA: food science -----------------------------------------------
    {
        "id": "gsa-nutrition-gov",
        "subject": "General Science & Ability",
        "title": "Nutrition.gov — federal nutrition guidance portal",
        "url": "https://www.nutrition.gov/",
        "publisher": "USDA / U.S. Department of Health and Human Services",
        "licence_hint": "US government work",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official federal nutrition portal; food science topic.",
    },
    {
        "id": "gsa-wikibooks-nutrition",
        "subject": "General Science & Ability",
        "title": "Nutrition — Wikibooks",
        "url": "https://en.wikibooks.org/wiki/Nutrition",
        "publisher": "Wikibooks contributors",
        "licence_hint": "CC BY-SA 4.0",
        "decision_hint": "allowed",
        "reason_hint": "Open-licensed nutrition textbook; personal_only per CC BY-SA rule.",
    },
    # ---- Optional subjects: sciences & maths ------------------------------
    # NOTE: OpenStax textbooks are CC BY-NC-SA 4.0 (non-commercial +
    # share-alike) — recorded as RESTRICTED, never used for drafts.
    {
        "id": "openstax-biology",
        "subject": "General Science & Ability",
        "title": "OpenStax Biology 2e",
        "url": "https://openstax.org/books/biology-2e/pages/1-introduction",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY-NC-SA 4.0",
        "decision_hint": "allowed",
        "reason_hint": "CC BY-NC-SA — non-commercial + share-alike; restricted.",
    },
    {
        "id": "openstax-chemistry",
        "subject": "General Science & Ability",
        "title": "OpenStax Chemistry 2e",
        "url": "https://openstax.org/books/chemistry-2e/pages/1-introduction",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY-NC-SA 4.0",
        "decision_hint": "allowed",
        "reason_hint": "CC BY-NC-SA — non-commercial + share-alike; restricted.",
    },
    {
        "id": "openstax-physics",
        "subject": "General Science & Ability",
        "title": "OpenStax University Physics Volume 1",
        "url": "https://openstax.org/books/university-physics-volume-1/pages/1-introduction",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY-NC-SA 4.0",
        "decision_hint": "allowed",
        "reason_hint": "CC BY-NC-SA — non-commercial + share-alike; restricted.",
    },
    {
        "id": "openstax-astronomy",
        "subject": "General Science & Ability",
        "title": "OpenStax Astronomy 2e",
        "url": "https://openstax.org/books/astronomy-2e/pages/1-introduction",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY-NC-SA 4.0",
        "decision_hint": "allowed",
        "reason_hint": "CC BY-NC-SA — non-commercial + share-alike; restricted.",
    },
    # ---- English technique (Precis & Composition / Essay) -----------------
    {
        "id": "plainlanguage-gov",
        "subject": "English Precis & Composition",
        "title": "PlainLanguage.gov — Federal Plain Language Guidelines",
        "url": "https://www.plainlanguage.gov/guidelines/",
        "publisher": "U.S. Plain Language Action and Information Network",
        "licence_hint": "US government work (public domain)",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Public-domain US government guidance on clear writing.",
    },
    {
        "id": "gutenberg-shakespeare",
        "subject": "English Literature",
        "title": "The Complete Works of William Shakespeare (Gutenberg)",
        "url": "https://www.gutenberg.org/files/100/100-0.txt",
        "publisher": "Project Gutenberg",
        "licence_hint": "public domain",
        "decision_hint": "allowed",
        "reason_hint": "Public-domain text; useful for literature/language study.",
        "pubYear": 1623,
    },
    # ---- Current Affairs ---------------------------------------------------
    {
        "id": "pid-releases",
        "subject": "Current Affairs",
        "title": "Press Information Department (PID) releases index",
        "url": "https://pid.gov.pk/press-release",
        "publisher": "Press Information Department, Government of Pakistan",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official government press releases for current affairs.",
    },
    {
        "id": "worldbank-pakistan",
        "subject": "Current Affairs",
        "title": "World Bank — Pakistan overview",
        "url": "https://www.worldbank.org/en/country/pakistan/overview",
        "publisher": "The World Bank",
        "licence_hint": "CC BY 4.0 (World Bank open data)",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official development data and reports.",
        # Text verifiably covers PA economic/energy/population topics
        # (GDP, inflation, energy prices, poverty headcount passages).
        "extraSubjects": ["Pakistan Affairs"],
    },
    {
        "id": "un-pakistan",
        "subject": "Current Affairs",
        "title": "United Nations Pakistan — country page",
        "url": "https://pakistan.un.org/en",
        "publisher": "United Nations",
        "licence_hint": "UN terms of use",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official UN office page for Pakistan.",
        # Text covers climate shocks, water security, multidimensional
        # poverty and economic volatility — usable for PA human-security
        # and economic topics where keywords match.
        "extraSubjects": ["Pakistan Affairs"],
    },
    # ---- Islamic Studies ----------------------------------------------------
    {
        "id": "fpsc-islamic-syllabus",
        "subject": "Islamic Studies / Ethics",
        "title": "FPSC syllabus — Islamic Studies & Comparative Religions",
        "url": "https://www.fpsc.gov.pk/uploads/syllabus/1767002683737_Syllabus-for-CE-2016-and-onwards.pdf",
        "publisher": "Federal Public Service Commission",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official syllabus; religious content still needs scholar review.",
    },
    # ---- Optional subjects: sciences & maths (OpenStax — all restricted) ---
    {
        "id": "openstax-microbiology",
        "subject": "Zoology",
        "title": "OpenStax Microbiology",
        "url": "https://openstax.org/books/microbiology/pages/1-introduction",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY-NC-SA 4.0",
        "decision_hint": "allowed",
        "reason_hint": "CC BY-NC-SA — non-commercial + share-alike; restricted.",
    },
    {
        "id": "openstax-precalculus",
        "subject": "Applied Mathematics",
        "title": "OpenStax Precalculus 2e",
        "url": "https://openstax.org/books/precalculus/pages/1-introduction-to-functions",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY-NC-SA 4.0",
        "decision_hint": "allowed",
        "reason_hint": "CC BY-NC-SA — non-commercial + share-alike; restricted.",
    },
    {
        "id": "openstax-statistics",
        "subject": "Statistics",
        "title": "OpenStax Introductory Statistics",
        "url": "https://openstax.org/books/introductory-statistics/pages/1-introduction",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY 4.0",
        "decision_hint": "allowed",
        "reason_hint": "CC BY — free to use with attribution.",
    },
    {
        "id": "openstax-psychology",
        "subject": "Psychology",
        "title": "OpenStax Psychology 2e",
        "url": "https://openstax.org/books/psychology-2e/pages/1-introduction",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY-NC-SA 4.0",
        "decision_hint": "allowed",
        "reason_hint": "CC BY-NC-SA — non-commercial + share-alike; restricted.",
    },
    {
        "id": "openstax-macroeconomics",
        "subject": "Economics",
        "title": "OpenStax Principles of Economics 3e",
        "url": "https://openstax.org/books/principles-economics-3e/pages/1-introduction",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY-NC-SA 4.0",
        "decision_hint": "allowed",
        "reason_hint": "CC BY-NC-SA — non-commercial + share-alike; restricted.",
    },
    # ---- Restricted examples (recorded, NOT used for drafts) ---------------
    {
        "id": "example-cc-by-sa",
        "subject": "Pakistan Affairs",
        "title": "Example CC BY-SA source (recorded only)",
        "url": "https://creativecommons.org/licenses/by-sa/4.0/",
        "publisher": "Creative Commons",
        "licence_hint": "CC BY-SA 4.0",
        "decision_hint": "restricted",
        "reason_hint": "Share-alike licence — recorded as restricted, not used for drafts.",
    },
    {
        "id": "example-cc-by-nc",
        "subject": "Pakistan Affairs",
        "title": "Example CC BY-NC source (recorded only)",
        "url": "https://creativecommons.org/licenses/by-nc/4.0/",
        "publisher": "Creative Commons",
        "licence_hint": "CC BY-NC 4.0",
        "decision_hint": "restricted",
        "reason_hint": "Non-commercial licence — recorded as restricted, not used for drafts.",
    },
    # ---- Skipped examples ---------------------------------------------------
    {
        "id": "skipped-prep-site",
        "subject": "Pakistan Affairs",
        "title": "Example prep site (not fetched)",
        "url": "https://www.cssprep.com/",
        "publisher": "unknown",
        "licence_hint": "none",
        "decision_hint": "skipped",
        "reason_hint": "Prep/academy site — not an allowed source.",
    },
    {
        "id": "skipped-scribd",
        "subject": "Pakistan Affairs",
        "title": "Example Scribd document (not fetched)",
        "url": "https://www.scribd.com/",
        "publisher": "Scribd Inc.",
        "licence_hint": "login-required / unclear",
        "decision_hint": "skipped",
        "reason_hint": "Login/document-sharing site — not allowed.",
    },
    # ---- csspastpapers.pk — terms check (NOT downloaded) -------------------
    {
        "id": "thirdparty-csspastpapers-pk",
        "subject": "CSS Administration",
        "title": "csspastpapers.pk — CSS past papers archive (terms reviewed)",
        "url": "https://csspastpapers.pk/",
        "publisher": "CSS Past Papers (third party)",
        "licence_hint": "no licence granted; site claims fair use for its own republication",
        "decision_hint": "skipped",
        "reason_hint": (
            "robots.txt allows content paths, but the Disclaimer only claims "
            "fair use for the site's own republication of FPSC papers and "
            "grants no licence for copying or automated download. Automated "
            "download therefore NOT performed; papers listed for manual fetch "
            "in data/sources/reports/."
        ),
    },
    # ---- FPSC official: MPT + publications (current site) ------------------
    {
        "id": "fpsc-mpt-syllabus",
        "subject": "CSS Administration",
        "title": "FPSC MPT Syllabus (MCQ-Based Preliminary Test)",
        "url": "https://www.fpsc.gov.pk/uploads/syllabus/1767073666057_MPT-Syllabus.pdf",
        "publisher": "Federal Public Service Commission",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official MPT syllabus PDF via /api/syllabus?category=CSS_MPT.",
        "scheme": "MPT",
    },
    {
        "id": "fpsc-mpt-rules",
        "subject": "CSS Administration",
        "title": "FPSC MPT Rules (S.R.O. 1516(I)/2021 amending CSS CE Rules)",
        "url": "https://www.fpsc.gov.pk/uploads/content/1785754052817_MPT_Rules.pdf",
        "publisher": "Federal Public Service Commission",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official MPT rules PDF linked from FPSC MPT Rules page.",
        "scheme": "MPT",
    },
    {
        "id": "fpsc-mpt-ce2027-notice",
        "subject": "CSS Administration",
        "title": "FPSC Public Notice — MPT for CSS CE-2027",
        "url": "https://www.fpsc.gov.pk/uploads/content/1785753970885_MPT_CE-2027.pdf",
        "publisher": "Federal Public Service Commission",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official MPT notice PDF linked from FPSC MPT page.",
        "scheme": "MPT",
        "year": "2027",
    },
    {
        "id": "fpsc-annual-report-2023",
        "subject": "CSS Administration",
        "title": "FPSC Annual Report 2023",
        "url": "https://www.fpsc.gov.pk/uploads/publications/1773723345940_Annual-Report-2023.pdf",
        "publisher": "Federal Public Service Commission",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official annual report via /api/publications (5.7 MB).",
        "year": "2023",
        "tier": "publication",
    },
    {
        "id": "fpsc-annual-report-2017",
        "subject": "CSS Administration",
        "title": "FPSC Annual Report 2017",
        "url": "https://www.fpsc.gov.pk/uploads/publications/1767173555248_Annual_Report_2017.pdf",
        "publisher": "Federal Public Service Commission",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official annual report via /api/publications (7.9 MB).",
        "year": "2017",
        "tier": "publication",
    },
    {
        "id": "fpsc-bulletin-64",
        "subject": "CSS Administration",
        "title": "FPSC News Bulletin 64th Edition",
        "url": "https://www.fpsc.gov.pk/uploads/publications/1767013549631_2025-08-15-08-21-24-FPSC-News-Bulliten-64th-Edtion.pdf",
        "publisher": "Federal Public Service Commission",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official bulletin via /api/publications.",
        "tier": "publication",
    },
    {
        "id": "fpsc-annual-report-2018-2022",
        "subject": "CSS Administration",
        "title": "FPSC Annual Reports 2018–2022 (too large to fetch)",
        "url": "https://www.fpsc.gov.pk/api/publications",
        "publisher": "Federal Public Service Commission",
        "licence_hint": "government publication",
        "official": True,
        "decision_hint": "skipped",
        "reason_hint": (
            "Official reports exist on /api/publications but are 78–206 MB "
            "each, above the 8 MB fetch cap; recorded for manual download."
        ),
        "year": "2018-2022",
        "tier": "publication",
    },
    # ---- web.archive.org captures of pre-2016 FPSC documents --------------
    {
        "id": "fpsc-archive-syllabus-2010",
        "subject": "CSS Administration",
        "title": "CSS Rules and Syllabus 2010 (archived FPSC PDF)",
        "url": "https://web.archive.org/web/20141023012309id_/http://www.fpsc.gov.pk/icms/admin/documents/forms/Css%20Rules%20and%20Syllabus%202010.pdf",
        "publisher": "Federal Public Service Commission (via Internet Archive)",
        "licence_hint": "government publication (archived)",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Pre-2016 official syllabus; CDX capture 2014-10-23.",
        "archiveTimestamp": "20141023012309",
        "archiveOriginalUrl": "http://www.fpsc.gov.pk/icms/admin/documents/forms/Css%20Rules%20and%20Syllabus%202010.pdf",
        "scheme": "CE-2010",
        "year": "2010",
        "tier": "syllabus",
    },
    {
        "id": "fpsc-archive-syllabus-ce2012",
        "subject": "CSS Administration",
        "title": "CE-2012 Rules and Syllabus (archived FPSC PDF)",
        "url": "https://web.archive.org/web/20120131025609id_/http://fpsc.gov.pk/icms/admin/documents/forms/CE-2012-Rules_and_Syllabus.pdf",
        "publisher": "Federal Public Service Commission (via Internet Archive)",
        "licence_hint": "government publication (archived)",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Pre-2016 official syllabus; CDX capture 2012-01-31.",
        "archiveTimestamp": "20120131025609",
        "archiveOriginalUrl": "http://fpsc.gov.pk/icms/admin/documents/forms/CE-2012-Rules_and_Syllabus.pdf",
        "scheme": "CE-2012",
        "year": "2012",
        "tier": "syllabus",
    },
    {
        "id": "fpsc-archive-syllabus-ce2014",
        "subject": "CSS Administration",
        "title": "CE-2014 Syllabus (archived FPSC PDF)",
        "url": "https://web.archive.org/web/20131126014419id_/http://www.fpsc.gov.pk/icms/admin/file/CE-2014%20Syllabus.pdf",
        "publisher": "Federal Public Service Commission (via Internet Archive)",
        "licence_hint": "government publication (archived)",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Pre-2016 official syllabus; CDX capture 2013-11-26.",
        "archiveTimestamp": "20131126014419",
        "archiveOriginalUrl": "http://www.fpsc.gov.pk/icms/admin/file/CE-2014%20Syllabus.pdf",
        "scheme": "CE-2014",
        "year": "2014",
        "tier": "syllabus",
    },
    {
        "id": "fpsc-archive-syllabus-ce2015",
        "subject": "CSS Administration",
        "title": "CE-2015 Syllabus (updated, archived FPSC PDF)",
        "url": "https://web.archive.org/web/20140801064254id_/http://www.fpsc.gov.pk/icms/admin/file/CE-15-Syllabus-updated.pdf",
        "publisher": "Federal Public Service Commission (via Internet Archive)",
        "licence_hint": "government publication (archived)",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Pre-2016 official syllabus; CDX capture 2014-08-01.",
        "archiveTimestamp": "20140801064254",
        "archiveOriginalUrl": "http://www.fpsc.gov.pk/icms/admin/file/CE-15-Syllabus-updated.pdf",
        "scheme": "CE-2015",
        "year": "2015",
        "tier": "syllabus",
    },
    {
        "id": "fpsc-archive-rules-ce2014",
        "subject": "CSS Administration",
        "title": "CE Rules 2014 (revised, archived FPSC PDF)",
        "url": "https://web.archive.org/web/20131008045129id_/http://www.fpsc.gov.pk/icms/admin/file/CE-Rules-2014-revised-03-10-2013.pdf",
        "publisher": "Federal Public Service Commission (via Internet Archive)",
        "licence_hint": "government publication (archived)",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Pre-2016 exam rules; CDX capture 2013-10-08.",
        "archiveTimestamp": "20131008045129",
        "archiveOriginalUrl": "http://www.fpsc.gov.pk/icms/admin/file/CE-Rules-2014-revised-03-10-2013.pdf",
        "scheme": "CE-2014",
        "year": "2014",
        "tier": "rules",
    },
    {
        "id": "fpsc-archive-result-css2011",
        "subject": "CSS Administration",
        "title": "CSS 2011 Final Result Press Note (archived)",
        "url": "https://web.archive.org/web/20120611202609id_/http://www.fpsc.gov.pk/icms/admin/file/CSS%202011%20Final%20Result%20Press%20Note.pdf",
        "publisher": "Federal Public Service Commission (via Internet Archive)",
        "licence_hint": "government publication (archived)",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official result press note; CDX capture 2012-06-11.",
        "archiveTimestamp": "20120611202609",
        "archiveOriginalUrl": "http://www.fpsc.gov.pk/icms/admin/file/CSS%202011%20Final%20Result%20Press%20Note.pdf",
        "scheme": "CSS-2011",
        "year": "2011",
        "tier": "result",
    },
    {
        "id": "fpsc-archive-result-ce2012",
        "subject": "CSS Administration",
        "title": "CE-2012 Final Result Press Note — Meritwise (archived)",
        "url": "https://web.archive.org/web/20130611201803id_/http://www.fpsc.gov.pk/icms/admin/file/Press%20Note%20CE-2012%20final%20result%20-%20Meritwise.pdf",
        "publisher": "Federal Public Service Commission (via Internet Archive)",
        "licence_hint": "government publication (archived)",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official merit list press note; CDX capture 2013-06-11.",
        "archiveTimestamp": "20130611201803",
        "archiveOriginalUrl": "http://www.fpsc.gov.pk/icms/admin/file/Press%20Note%20CE-2012%20final%20result%20-%20Meritwise.pdf",
        "scheme": "CE-2012",
        "year": "2012",
        "tier": "result",
    },
    {
        "id": "fpsc-archive-notice-ce2015",
        "subject": "CSS Administration",
        "title": "CE-2015 Public Notice (archived FPSC PDF)",
        "url": "https://web.archive.org/web/20140912065412id_/http://www.fpsc.gov.pk/icms/admin/file/CE-15-Public%20Notice.pdf",
        "publisher": "Federal Public Service Commission (via Internet Archive)",
        "licence_hint": "government publication (archived)",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official advertisement notice; CDX capture 2014-09-12.",
        "archiveTimestamp": "20140912065412",
        "archiveOriginalUrl": "http://www.fpsc.gov.pk/icms/admin/file/CE-15-Public%20Notice.pdf",
        "scheme": "CE-2015",
        "year": "2015",
        "tier": "notice",
    },
    # ---- GSA: production_ok US-government + CC BY / public domain ---------
    {
        "id": "gsa-nasa-solar-system",
        "subject": "General Science & Ability",
        "title": "NASA Science — Solar System Exploration",
        "url": "https://science.nasa.gov/solar-system/",
        "publisher": "NASA",
        "licence_hint": (
            "NASA media usage guidelines: NASA content generally not subject "
            "to copyright in the United States; free for educational/"
            "informational use with acknowledgment"
        ),
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "US government space-science pages; covers physical sciences topic.",
    },
    {
        "id": "gsa-nasa-earth",
        "subject": "General Science & Ability",
        "title": "NASA Science — Earth",
        "url": "https://science.nasa.gov/earth/",
        "publisher": "NASA",
        "licence_hint": (
            "NASA media usage guidelines: NASA content generally not subject "
            "to copyright in the United States; free for educational/"
            "informational use with acknowledgment"
        ),
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "US government earth-science pages; atmosphere/environment topics.",
    },
    {
        "id": "gsa-medlineplus-health",
        "subject": "General Science & Ability",
        "title": "MedlinePlus — Health Topics (NLM/NIH)",
        "url": "https://medlineplus.gov/healthtopics.html",
        "publisher": "U.S. National Library of Medicine",
        "licence_hint": (
            "public domain — medlineplus.gov/copyright.html: 'Content on "
            "MedlinePlus is in the public domain (not copyrighted)'"
        ),
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Public-domain health/science reference; biological sciences.",
    },
    {
        "id": "gsa-medlineplus-anatomy",
        "subject": "General Science & Ability",
        "title": "MedlinePlus — Anatomy (NLM/NIH)",
        "url": "https://medlineplus.gov/anatomy.html",
        "publisher": "U.S. National Library of Medicine",
        "licence_hint": (
            "public domain — medlineplus.gov/copyright.html: 'Content on "
            "MedlinePlus is in the public domain (not copyrighted)'"
        ),
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Public-domain anatomy reference; cell/structure topics.",
    },
    {
        "id": "gsa-medlineplus-genetics",
        "subject": "General Science & Ability",
        "title": "MedlinePlus — Genetics (NLM/NIH)",
        "url": "https://medlineplus.gov/genetics/",
        "publisher": "U.S. National Library of Medicine",
        "licence_hint": (
            "public domain — medlineplus.gov/copyright.html: 'Content on "
            "MedlinePlus is in the public domain (not copyrighted)'"
        ),
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Public-domain genetics reference; basis of life topics.",
    },
    {
        "id": "gsa-medlineplus-nutrition",
        "subject": "General Science & Ability",
        "title": "MedlinePlus — Nutrition (NLM/NIH)",
        "url": "https://medlineplus.gov/nutrition.html",
        "publisher": "U.S. National Library of Medicine",
        "licence_hint": (
            "public domain — medlineplus.gov/copyright.html: 'Content on "
            "MedlinePlus is in the public domain (not copyrighted)'"
        ),
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Public-domain nutrition reference; vitamins/minerals/fats topics.",
    },
    {
        "id": "gsa-epa-topics",
        "subject": "General Science & Ability",
        "title": "U.S. EPA — Environmental Topics",
        "url": "https://www.epa.gov/environmental-topics",
        "publisher": "U.S. Environmental Protection Agency",
        "licence_hint": "US government work",
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official EPA topic pages; atmosphere/hydrosphere topics.",
    },
    {
        "id": "gsa-nist-itl",
        "subject": "General Science & Ability",
        "title": "NIST — Information Technology Laboratory",
        "url": "https://www.nist.gov/itl",
        "publisher": "National Institute of Standards and Technology",
        "licence_hint": (
            "US government work — nist.gov/copyrights: NIST software not "
            "subject to copyright protection within the United States"
        ),
        "official": True,
        "decision_hint": "allowed",
        "reason_hint": "Official NIST IT pages; computer fundamentals topic.",
    },
    {
        "id": "gsa-openstax-precalculus",
        "subject": "General Science & Ability",
        "title": "OpenStax Precalculus 2e (quantitative ability)",
        "url": "https://openstax.org/books/precalculus/pages/1-introduction-to-functions",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY 4.0",
        "decision_hint": "allowed",
        "reason_hint": "CC BY — free for production with attribution; supports quantitative reasoning.",
    },
    {
        "id": "gsa-openstax-statistics",
        "subject": "General Science & Ability",
        "title": "OpenStax Introductory Statistics (quantitative ability)",
        "url": "https://openstax.org/books/introductory-statistics/pages/1-introduction",
        "publisher": "OpenStax / Rice University",
        "licence_hint": "CC BY 4.0",
        "decision_hint": "allowed",
        "reason_hint": "CC BY — free for production with attribution; supports quantitative reasoning.",
    },
    {
        "id": "gsa-gutenberg-mill-logic",
        "subject": "General Science & Ability",
        "title": "A System of Logic — John Stuart Mill (Gutenberg)",
        "url": "https://www.gutenberg.org/files/35420/35420-0.txt",
        "publisher": "Project Gutenberg",
        "licence_hint": "public domain (Project Gutenberg ebook 35420)",
        "decision_hint": "allowed",
        "reason_hint": "Public-domain logic text; logical/analytical reasoning topic.",
        "pubYear": 1843,
    },
    # ---- Precis & Composition: public-domain grammar/usage (Gutenberg) ----
    {
        "id": "precis-gutenberg-king-english",
        "subject": "English Precis & Composition",
        "title": "The King's English — H.W. & F.G. Fowler (Gutenberg)",
        "url": "https://www.gutenberg.org/files/75439/75439-0.txt",
        "publisher": "Project Gutenberg",
        "licence_hint": "public domain in the USA (Project Gutenberg ebook 75439)",
        "decision_hint": "allowed",
        "reason_hint": "PD usage guide; confusable words, grammar, sentence correction.",
        "pubYear": 1924,
    },
    {
        "id": "precis-gutenberg-devlin",
        "subject": "English Precis & Composition",
        "title": "How to Speak and Write Correctly — Joseph Devlin (Gutenberg)",
        "url": "https://www.gutenberg.org/files/6409/6409.txt",
        "publisher": "Project Gutenberg",
        "licence_hint": "public domain (Project Gutenberg ebook 6409)",
        "decision_hint": "allowed",
        "reason_hint": "PD usage manual; grammar, vocabulary, sentence correction.",
        "pubYear": 1910,
    },
    {
        "id": "precis-gutenberg-wood",
        "subject": "English Precis & Composition",
        "title": "Practical Grammar and Composition — Thomas Wood (Gutenberg)",
        "url": "https://www.gutenberg.org/files/22577/22577.txt",
        "publisher": "Project Gutenberg",
        "licence_hint": "public domain (Project Gutenberg ebook 22577)",
        "decision_hint": "allowed",
        "reason_hint": "PD grammar + composition text; precis-style writing topic.",
        "pubYear": 1914,
    },
]

# ---------------------------------------------------------------------------


class _TextExtractor(HTMLParser):
    """Very small HTML→text extractor (good enough for licence sniffing)."""

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)

    def text(self) -> str:
        return re.sub(r"[ \t]+", " ", "\n".join(self.parts))


def _http_get(url: str, timeout: int = FETCH_TIMEOUT) -> tuple[int, bytes, str]:
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return (
                response.status,
                response.read(FETCH_MAX_BYTES),
                response.headers.get("Content-Type", ""),
            )
    except Exception as exc:
        # Fallback: some hosts (gov sites) fail Python's TLS stack on this
        # machine while curl succeeds. Still read-only, same UA.
        return _curl_get(url, timeout, exc)


def _curl_get(
    url: str, timeout: int, original_exc: Exception
) -> tuple[int, bytes, str]:
    import subprocess
    import tempfile

    with tempfile.NamedTemporaryFile(delete=False, suffix=".bin") as tmp:
        tmp_path = tmp.name
    try:
        proc = subprocess.run(
            [
                "curl.exe", "-sS", "-L", "--max-time", str(timeout),
                "-A", USER_AGENT, "-o", tmp_path,
                "-w", "%{http_code}\n%{content_type}", url,
            ],
            capture_output=True, text=True, timeout=timeout + 20,
        )
        out = (proc.stdout or "").strip().splitlines()
        status = int(out[0]) if out and out[0].isdigit() else 0
        content_type = out[1] if len(out) > 1 else ""
        data = Path(tmp_path).read_bytes() if Path(tmp_path).exists() else b""
        if status == 0 or proc.returncode != 0 and not data:
            raise original_exc
        return status, data[:FETCH_MAX_BYTES], content_type
    except Exception:
        raise original_exc
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def _robots_allows(url: str) -> tuple[bool, str]:
    """Return (allowed, note). Fetches robots.txt once per host."""
    parsed = urllib.parse.urlparse(url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    try:
        status, body, _ = _http_get(robots_url, timeout=15)
    except Exception as exc:
        # No robots.txt or unreachable -> assume allowed (standard practice).
        return True, f"robots.txt unavailable ({type(exc).__name__})"
    if status >= 400:
        return True, f"robots.txt HTTP {status}"
    parser = urllib.robotparser.RobotFileParser()
    parser.parse(body.decode("utf-8", errors="replace").splitlines())
    if not parser.can_fetch(USER_AGENT, url):
        return False, "robots.txt disallows this path"
    return True, "robots.txt ok"


_LICENCE_PATTERNS = [
    (re.compile(r"creative commons[^\n]{0,80}", re.I), "CC licence mention"),
    (re.compile(r"public domain", re.I), "public domain"),
    (re.compile(r"cc by(?:-nc|-sa|-nd)?", re.I), "CC licence code"),
    (re.compile(r"all rights reserved", re.I), "all rights reserved"),
    (re.compile(r"open government licence", re.I), "OGL"),
]


_BOOK_LICENCE_RE = re.compile(r'"license"\s*:\s*\{\s*"url"\s*:\s*"([^"]+)"')


def _licence_from_book_json(html: str) -> dict | None:
    """Per-book licence from the page's own structured ``license`` metadata.

    This is authoritative for the specific book — unlike a site-wide footer
    that may mention other licences (e.g. "except where otherwise noted").
    """
    match = _BOOK_LICENCE_RE.search(html or "")
    if not match:
        return None
    url = match.group(1)
    for marker, name in _CC_URL_TO_LICENCE.items():
        if marker in url:
            commercial, share = _LICENCE_FLAGS[name]
            return {
                "licence": name,
                "licenceUrl": url,
                "commercialUse": commercial,
                "shareAlike": share,
                "licenceSource": "book-json",
            }
    return {"licence": url, "licenceUrl": url, "licenceSource": "book-json"}


def _sniff_licence(text: str) -> str:
    """Best-effort licence text found on the fetched page (weak signal —
    a stray 'NC-SA' mention must not override the book's own licence)."""
    hits = []
    for pattern, label in _LICENCE_PATTERNS:
        match = pattern.search(text or "")
        if match:
            hits.append(match.group(0).strip()[:120])
    return " | ".join(dict.fromkeys(hits)) if hits else "not found"


def _sniff_licence_to_flags(found: str) -> tuple[str, str, str] | None:
    """Map sniffed licence text to (licence, commercialUse, shareAlike).

    Only returns flags when the found text clearly states a CC licence —
    vague mentions (e.g. a footer listing many licences) stay unknown.
    """
    low = (found or "").lower()
    nc = "noncommercial" in low or "non-commercial" in low or "by-nc" in low or "by nc" in low
    sa = "sharealike" in low or "share-alike" in low or "by-sa" in low or "by sa" in low
    nd = "by-nd" in low or "by nd" in low
    if "by-nc-sa" in low or "nc-sa" in low or "nc sa" in low:
        return "CC BY-NC-SA 4.0", "no", "yes"
    if nc and sa:
        return "CC BY-NC-SA 4.0", "no", "yes"
    if nc:
        return "CC BY-NC 4.0", "no", "no"
    if sa:
        return "CC BY-SA 4.0", "yes", "yes"
    if nd:
        return "CC BY-ND 4.0", "yes", "no"
    if "cc by" in low or "creative commons attribution" in low:
        return "CC BY 4.0", "yes", "no"
    if "public domain" in low:
        return "public domain", "yes", "no"
    if "open government licence" in low:
        return "OGL", "yes", "no"
    return None


def _use_scope(record: dict) -> str:
    """production_ok | personal_only | blocked.

    Official sources and CC BY / public-domain material may ship in
    production. NC or SA licences are personal_only (usable for lessons
    while APP_MODE=personal). Anything skipped/restricted/unknown-licence
    non-official content is blocked. BLOCKED_SOURCE_IDS (religious
    texts pending scholar review) are always blocked.
    """
    if record.get("id") in BLOCKED_SOURCE_IDS:
        return "blocked"
    decision = record.get("decision")
    if decision != "allowed":
        return "blocked"
    commercial = (record.get("commercialUse") or "").lower()
    share = (record.get("shareAlike") or "").lower()
    if commercial == "no" or share == "yes":
        return "personal_only"
    licence = (record.get("licence") or record.get("licenceFound") or "").lower()
    known_free = any(
        k in licence
        for k in ("cc by", "public domain", "ogl", "open government", "government publication")
    )
    if known_free or record.get("official"):
        return "production_ok"
    return "personal_only"


def _looks_like_pdf(content_type: str, data: bytes) -> bool:
    return "pdf" in (content_type or "").lower() or data[:5] == b"%PDF-"


def _pdf_text(pdf_bytes: bytes) -> str:
    """Extract text from PDF bytes with pypdf; '' on any failure."""
    try:
        import io

        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_bytes))
        parts = []
        for page in reader.pages:
            parts.append(page.extract_text() or "")
        return "\n".join(parts)
    except Exception:
        return ""


_RESTRICTIVE_LICENCE = re.compile(r"noncommercial|non-commercial|sharealike|share-alike|by-nc|by-sa|by-nc-sa", re.I)


def fetch_source(candidate: dict, pause: float = REQUEST_PAUSE_SECONDS) -> dict:
    """Fetch one candidate and return its library record."""
    verified = VERIFIED_LICENCES.get(candidate["id"]) or {}
    hint_flags = _sniff_licence_to_flags(candidate.get("licence_hint") or "")
    record = {
        "id": candidate["id"],
        "subject": candidate.get("subject") or "",
        "title": candidate.get("title") or "",
        "url": candidate.get("url") or "",
        "accessDate": datetime.now(timezone.utc).date().isoformat(),
        "publisher": candidate.get("publisher") or "",
        "official": bool(candidate.get("official")),
        "licenceText": candidate.get("licence_hint") or "",
        "licence": verified.get("licence") or (hint_flags[0] if hint_flags else ""),
        "licenceUrl": verified.get("licenceUrl") or "",
        "licenceChecked": verified.get("checked") or "",
        "licenceFound": "",
        "licenceSource": "verified" if verified else ("hint" if hint_flags else ""),
        "commercialUse": verified.get("commercialUse") or (hint_flags[1] if hint_flags else "unknown"),
        "shareAlike": verified.get("shareAlike") or (hint_flags[2] if hint_flags else "unknown"),
        "useScope": "",
        "decision": candidate.get("decision_hint") or "allowed",
        "reason": candidate.get("reason_hint") or "",
        "fetched": False,
        "httpStatus": None,
        "bytes": 0,
        "error": "",
        "robots": "",
    }
    for key in _OPTIONAL_FIELDS:
        if candidate.get(key):
            record[key] = candidate[key]
    extra = list(record.get("extraSubjects") or [])
    for subj in EXTRA_SUBJECT_OVERRIDES.get(record["id"], []):
        if subj not in extra:
            extra.append(subj)
    if extra:
        record["extraSubjects"] = extra
    if record["id"] in BLOCKED_SOURCE_IDS:
        record["useScope"] = "blocked"
        record["reason"] = (
            (record.get("reason") or "")
            + " BLOCKED: religious content requires scholar-verified sources only."
        ).strip()
    pub_year = record.get("pubYear")
    if isinstance(pub_year, int):
        # "dated" = published more than 80 years ago — lessons built from
        # such sources carry a "check modern usage" flag.
        record["dated"] = pub_year < datetime.now(timezone.utc).year - 80
    if record["decision"] == "skipped":
        record["fetched"] = False
        record["reason"] = record["reason"] or "Skipped by policy."
        record["useScope"] = _use_scope(record)
        return record

    allowed, robots_note = _robots_allows(record["url"])
    record["robots"] = robots_note
    if not allowed:
        record["decision"] = "skipped"
        record["reason"] = f"Blocked by robots.txt ({robots_note})."
        record["useScope"] = _use_scope(record)
        return record

    try:
        status, data, content_type = _http_get(record["url"])
    except urllib.error.HTTPError as exc:
        record["httpStatus"] = exc.code
        record["decision"] = "not-found" if exc.code == 404 else "skipped"
        record["error"] = f"HTTP {exc.code}"
        record["reason"] = record["reason"] or f"HTTP {exc.code} on fetch."
        record["useScope"] = _use_scope(record)
        return record
    except Exception as exc:
        record["decision"] = "not-found"
        record["error"] = f"{type(exc).__name__}: {exc}"[:200]
        record["reason"] = record["reason"] or "Fetch failed."
        record["useScope"] = _use_scope(record)
        return record
    finally:
        time.sleep(pause)

    record["httpStatus"] = status
    record["bytes"] = len(data)
    record["fetched"] = True

    if _looks_like_pdf(content_type, data):
        pdf_bytes = data[:FETCH_MAX_BYTES]
        out = RAW_DIR / f"{record['id']}.pdf"
        out.write_bytes(pdf_bytes)
        record["pdfAs"] = out.name
        record["licenceFound"] = "not found (PDF)"
        # Extract a text layer so lesson drafting can excerpt the PDF.
        text = _pdf_text(pdf_bytes)
        if text:
            (RAW_DIR / f"{record['id']}.txt").write_text(
                text[:MAX_TEXT_BYTES], encoding="utf-8"
            )
            record["savedAs"] = f"{record['id']}.txt"
        record["useScope"] = _use_scope(record)
        return record

    html = data.decode("utf-8", errors="replace")
    extractor = _TextExtractor()
    try:
        extractor.feed(html)
        page_text = extractor.text()
    except Exception:
        page_text = html
    page_text = page_text.strip()
    book_licence = _licence_from_book_json(html)
    if book_licence and not record["licence"]:
        record.update(book_licence)
        record["licenceSource"] = "book-json"
    elif not record["licence"]:
        # Fallback: page text only. A stray "NC-SA" mention here does NOT
        # set commercialUse/shareAlike — those stay "unknown" unless the
        # book's own metadata confirmed them.
        record["licenceFound"] = _sniff_licence(page_text[:200_000])
        sniffed = _sniff_licence_to_flags(record["licenceFound"])
        if sniffed:
            record["licence"], record["commercialUse"], record["shareAlike"] = sniffed
            record["licenceSource"] = "page-text"
    else:
        record["licenceFound"] = _sniff_licence(page_text[:200_000])
    (RAW_DIR / f"{record['id']}.txt").write_text(
        page_text[:MAX_TEXT_BYTES], encoding="utf-8"
    )
    record["savedAs"] = f"{record['id']}.txt"
    record["useScope"] = _use_scope(record)
    return record


def load_existing() -> dict[str, dict]:
    records: dict[str, dict] = {}
    if LIBRARY_PATH.is_file():
        for line in LIBRARY_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            records[rec.get("id") or ""] = rec
    return records


def save_library(records: dict[str, dict]) -> None:
    SOURCES_DIR.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps(records[key], ensure_ascii=False)
        for key in sorted(records)
    ]
    LIBRARY_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(args) -> dict:
    SOURCES_DIR.mkdir(parents=True, exist_ok=True)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    records = {} if args.refresh else load_existing()
    todo = [
        c
        for c in CANDIDATES
        if (args.subject is None or c.get("subject") == args.subject)
        and (args.refresh or c["id"] not in records)
    ]
    summary = {
        "candidates": len(CANDIDATES),
        "toFetch": len(todo),
        "dryRun": bool(args.dry_run),
        "pausedSeconds": args.pause,
        "fetched": 0,
        "byDecision": {},
    }
    for candidate in todo:
        if args.dry_run:
            record = {
                "id": candidate["id"],
                "subject": candidate.get("subject"),
                "url": candidate.get("url"),
                "decision": candidate.get("decision_hint"),
            }
        else:
            record = fetch_source(candidate, pause=args.pause)
            records[record["id"]] = record
            summary["fetched"] += 1 if record.get("fetched") else 0
            record_progress(
                "build-source-library",
                status="running",
                progress=f"{summary['fetched']}/{len(todo)} sources fetched",
            )
        decision = record.get("decision") or "?"
        summary["byDecision"][decision] = summary["byDecision"].get(decision, 0) + 1
    if not args.dry_run:
        save_library(records)
        record_progress(
            "build-source-library",
            status="done",
            finishedAt=utcnow_iso(),
            progress=(
                f"{len(records)} sources in library; "
                f"{summary['byDecision']}"
            ),
        )
    summary["librarySize"] = len(records)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subject", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--pause", type=float, default=REQUEST_PAUSE_SECONDS)
    args = parser.parse_args()
    print(json.dumps(run(args), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
