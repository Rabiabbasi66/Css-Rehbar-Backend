"""Syllabus topic taxonomy and deterministic keyword tagger for CSS past papers.

Every canonical subject has a small list of syllabus-style topics. Code rules
run first and only questions with no keyword match are sent to the AI queue.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.data.subjects import list_all_subjects

TAXONOMY_VERSION = "phase3-v1"


@dataclass(frozen=True)
class TopicRule:
    id: str
    title: str
    pattern: re.Pattern[str]

    def to_dict(self) -> dict:
        return {"id": self.id, "title": self.title}


@dataclass(frozen=True)
class TagResult:
    topic_id: str
    topic_title: str
    score: int
    matched_terms: tuple[str, ...] = ()


def _rule(topic_id: str, title: str, *keywords: str) -> TopicRule:
    parts: list[str] = []
    for keyword in keywords:
        cleaned = keyword.strip().lower()
        if not cleaned:
            continue
        escaped = re.escape(cleaned).replace(r"\ ", r"\s+")
        parts.append(escaped + r"\w*")
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(parts) + r")(?!\w)", re.I)
    return TopicRule(id=topic_id, title=title, pattern=pattern)


def _subject_key(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")


SUBJECT_TOPICS: dict[str, tuple[TopicRule, ...]] = {
    "English Essay": (
        _rule("essay-governance", "Governance, Democracy & Institutions", "governance", "democracy", "democratic", "parliament", "election", "bureaucracy", "accountability", "rule of law", "corruption", "transparency", "institution", "judiciary", "civil service"),
        _rule("essay-economy", "Economy, Trade & Development", "economy", "economic", "inflation", "taxation", "tax", "fiscal", "trade", "investment", "debt", "poverty", "unemployment", "gdp", "budget", "industry", "industrial", "agriculture", "development", "growth", "imf"),
        _rule("essay-society", "Society, Education & Culture", "society", "social", "education", "gender", "women", "woman", "youth", "population", "health", "culture", "cultural", "media", "urban", "family", "inequality", "human rights", "minority", "religion"),
        _rule("essay-environment", "Environment, Water & Climate", "climate", "environment", "environmental", "water", "energy", "pollution", "forest", "disaster", "flood", "sustainable", "ecology", "waste", "heatwave", "smog"),
        _rule("essay-science-tech", "Science, Technology & Innovation", "science", "scientific", "technology", "technological", "digital", "artificial intelligence", "internet", "cyber", "innovation", "research", "space", "nuclear", "biotechnology", "social media", "robot"),
        _rule("essay-foreign", "International Affairs & Foreign Policy", "foreign", "diplomacy", "diplomatic", "international", "geopolitics", "geopolitical", "china", "india", "afghanistan", "kashmir", "global", "war", "peace", "alliance", "united nations", "terrorism", "geopolitical"),
        _rule("essay-ideology-history", "Ideology, History & National Identity", "ideology", "history", "islam", "islamic", "civilization", "colonial", "partition", "nationalism", "identity", "extremism", "terrorism", "democracy", "freedom", "equality", "justice", "character"),
    ),
    "English Precis & Composition": (
        _rule("precis-summary", "Precis, Summary & Comprehension", "precis", "précis", "passage", "summary", "suggest an apt title", "answer the questions", "comprehension", "read the following"),
        _rule("grammar-correction", "Sentence Correction & Grammar", "correct", "sentence", "grammar", "grammatical", "error", "incorrect", "underlined", "rewrite", "re-write", "tense", "subject-verb", "verb", "re-write the following"),
        _rule("punctuation", "Punctuation & Capitalisation", "punctuate", "punctuation", "capitalize", "capitalise", "comma", "apostrophe", "colon", "semicolon", "quotation"),
        _rule("prepositions", "Prepositions & Fill in the Blanks", "preposition", "blanks", "fill in", "appropriate preposition"),
        _rule("vocabulary-idioms", "Vocabulary, Pairs & Idioms", "pair of words", "pairs of words", "synonym", "antonym", "idiom", "meaning", "sentence clearly", "vocabulary", "blurt", "apathy", "denouement", "fill in the blanks"),
        _rule("translation", "Translation & Idiomatic Expression", "translate", "translation", "idiomatic", "figurative", "urdu", "into english"),
    ),
    "General Science & Ability": (
        _rule("physical-sciences", "Physics & Chemistry", "physics", "force", "motion", "energy", "light", "sound", "electric", "magnet", "atom", "nucleus", "chemistry", "acid", "base", "chemical", "reaction", "gas", "temperature"),
        _rule("biological-sciences", "Biology & Human Body", "cell", "dna", "gene", "protein", "enzyme", "human body", "blood", "heart", "brain", "hormone", "photosynthesis", "plant", "animal", "virus", "bacteria", "disease", "vitamin", "respiration"),
        _rule("earth-space", "Earth & Space Sciences", "earth", "planet", "solar system", "moon", "sun", "star", "galaxy", "universe", "atmosphere", "weather", "geology", "volcano", "earthquake", "ocean", "planet"),
        _rule("mathematics-ability", "Mathematics & Quantitative Ability", "ratio", "percentage", "average", "profit", "loss", "interest", "speed", "distance", "equation", "algebra", "geometry", "probability", "number series", "matrix", "logarithm", "fraction", "angle", "area"),
        _rule("logic-analytical", "Logical & Analytical Reasoning", "logic", "logical", "analogy", "odd one out", "series", "ordering", "ranking", "direction", "coding", "puzzle", "syllogism", "blood relation", "venn", "chronology", "cause"),
        _rule("technology-computers", "Computers & Technology", "computer", "internet", "software", "hardware", "database", "network", "artificial intelligence", "robot", "laser", "radar", "satellite", "gps", "email", "binary", "memory"),
        _rule("environment-general", "Environment, Agriculture & Everyday Science", "environment", "pollution", "climate", "ozone", "greenhouse", "ecosystem", "biodiversity", "water", "soil", "agriculture", "food", "nutrition", "food chain"),
    ),
    "Current Affairs": (
        _rule("pakistan-current", "Pakistan Affairs (Current)", "pakistan", "imf", "parliament", "election", "army", "government", "province", "budget", "ecnec", "economic survey", "psdp", "senate", "national assembly", "chief minister"),
        _rule("international-current", "International Relations & Conflicts", "international", "united nations", "bilateral", "treaty", "summit", "diplomacy", "china", "india", "russia", "saudi", "iran", "afghanistan", "gaza", "israel", "palestine", "ukraine", "nato", "brics", "sco"),
        _rule("economy-development", "Economy, Trade & Development", "economy", "economic", "trade", "investment", "cpec", "gdp", "inflation", "debt", "imf", "world bank", "asian development", "export", "import", "fiscal", "monetary", "tariff", "remittance"),
        _rule("science-health-current", "Science, Technology & Health", "technology", "artificial intelligence", "space", "satellite", "nuclear", "missile", "cyber", "semiconductor", "5g", "vaccine", "pandemic", "health", "climate", "energy", "nuclear"),
        _rule("sports-awards", "Sports, Culture & Awards", "sports", "cricket", "olympic", "award", "prize", "nobel", "oscar", "film", "festival", "conference", "expo", "trophy", "championship", "medal"),
        _rule("environment-disasters", "Environment, Climate & Disasters", "climate", "environment", "cop", "emission", "carbon", "water", "flood", "heatwave", "disaster", "earthquake", "rainfall", "glacier", "smog"),
    ),
    "Pakistan Affairs": (
        _rule("ideology-movement", "Ideology & Pakistan Movement", "ideology", "two nation", "pakistan movement", "muslim league", "jinnah", "iqbal", "sir syed", "lahore resolution", "khilafat", "partition", "1937", "1940", "1946", "pakistan resolution", "separate electorate"),
        _rule("constitutional-history", "Constitutional & Political History", "constitution", "constitutionalism", "objective resolution", "1956", "1962", "1973", "amendment", "basic law", "federalism", "assembly", "president", "prime minister", "electoral"),
        _rule("political-governance", "Governance, Military & Politics", "ayub", "yahya", "bhutto", "zia", "nawaz", "benazir", "musharraf", "martial law", "military", "politics", "political party", "election", "democracy", "governance", "bureaucracy", "accountability", "civil service", "corruption"),
        _rule("economy-development", "Economy, Agriculture & Development", "economy", "economic", "agriculture", "industry", "industrial", "taxation", "budget", "planning", "five year", "development", "trade", "energy", "water", "cpec", "imf", "poverty", "unemployment", "remittance"),
        _rule("foreign-policy", "Foreign Policy & Kashmir", "foreign policy", "kashmir", "india", "china", "afghanistan", "usa", "united states", "soviet", "russia", "saudi", "iran", "oic", "united nations", "sco", "cpec", "gulf", "war on terror", "diplomacy", "nuclear"),
        _rule("society-culture", "Society, Culture & Education", "society", "social", "culture", "cultural", "language", "urdu", "education", "women", "woman", "minority", "minorities", "population", "urbanization", "health", "media", "religion", "sectarian", "extremism", "national integration"),
        _rule("geography-resources", "Geography, Water & Natural Resources", "geography", "river", "indus", "water", "energy", "mineral", "natural resource", "climate", "province", "balochistan", "khyber", "pakhtunkhwa", "punjab", "sindh", "gilgit", "baltistan", "irrigation", "dam"),
    ),
    "Islamic Studies / Ethics": (
        _rule("quran-tafsir", "Quran, Revelation & Tafsir", "quran", "qur'an", "surah", "ayah", "tafsir", "tawil", "revelation", "wahi", "verse", "scripture", "interpretation", "recitation", "holy book"),
        _rule("hadith-sunnah", "Hadith, Sunnah & Seerah", "hadith", "sunnah", "prophet", "nabi", "muhammad", "seerah", "ghazwa", "ghazwat", "companions", "sahaba", "holy prophet", "pbuh", "migration", "hijra"),
        _rule("belief-akhirah", "Beliefs, Tawhid & Hereafter", "belief", "tawhid", "tauhid", "oneness", "angel", "akhirah", "hereafter", "resurrection", "predestination", "qadar", "faith", "iman", "shirk", "prophethood", "risalah", "life after death", "day of judgement"),
        _rule("ibadah-worship", "Prayer, Fasting, Zakat & Hajj", "prayer", "salah", "salat", "fasting", "sawm", "zakat", "hajj", "worship", "ibadah", "mosque", "ramadan", "pilgrimage", "ablution", "tayammum"),
        _rule("ethics-morality", "Ethics, Morality & Character", "ethic", "ethical", "moral", "character", "akhlaq", "honesty", "justice", "human dignity", "tolerance", "forgiveness", "truth", "responsibility", "self-purification", "tazkiyah", "accountability", "dignity", "kindness"),
        _rule("family-society-economy", "Family, Society & Economic Ethics", "family", "marriage", "divorce", "inheritance", "women", "woman", "social", "society", "economy", "interest", "riba", "trade", "business", "poverty", "welfare", "dower", "guardian", "education"),
        _rule("law-history-state", "Islamic Law, History & State", "fiqh", "shariah", "sharia", "law", "ijtihad", "ijma", "qiyas", "caliph", "khilafat", "state", "governance", "extremism", "jihad", "war", "peace", "treaty", "constitution", "minority", "human rights"),
    ),
    "Accountancy & Auditing": (
        _rule("financial-accounting", "Financial Accounting & Reporting", "financial statement", "statement of financial position", "balance sheet", "income statement", "profit or loss", "ifrs", "ias", "revenue", "inventory", "depreciation", "provision", "asset", "liability", "equity", "ledger", "trial balance", "accounting", "accountant", "statement"),
        _rule("consolidation", "Consolidation & Business Combinations", "consolidated", "goodwill", "acquisition", "subsidiary", "associate", "group", "business combination", "fair value", "non-controlling", "holding company"),
        _rule("cost-management", "Cost & Management Accounting", "cost", "budget", "variance", "standard costing", "marginal costing", "absorption", "overhead", "break-even", "contribution", "flexed budget", "incremental", "performance", "decision", "pricing", "activity based"),
        _rule("auditing-assurance", "Auditing & Assurance", "audit", "auditor", "assurance", "opinion", "materiality", "internal control", "risk", "evidence", "sampling", "fraud", "going concern", "review", "compliance", "isae", "isa", "engagement"),
        _rule("corporate-finance", "Corporate Finance & Taxation", "finance", "capital", "share", "dividend", "valuation", "investment", "cash flow", "working capital", "ratio", "lease", "tax", "financing", "cost of capital", "budgeting", "npv", "irr"),
        _rule("professional-ethics", "Professional Ethics & Governance", "ethic", "independence", "confidentiality", "professional", "code of conduct", "integrity", "conflict of interest", "governance", "corporate governance"),
    ),
    "Agriculture & Forestry": (
        _rule("agronomy-crops", "Agronomy & Field Crops", "crop", "wheat", "rice", "maize", "cotton", "sugarcane", "sowing", "harvest", "irrigation", "fertilizer", "seed", "yield", "agronomy", "cropping", "rotation", "weed", "tillage", "cereal"),
        _rule("soil-water", "Soil Science & Water Management", "soil", "erosion", "salinity", "sodicity", "water", "irrigation", "drainage", "conservation", "moisture", "loam", "clay", "fertility", "nutrient", "waterlogging", "aquifer"),
        _rule("horticulture", "Horticulture & Post-Harvest", "horticulture", "fruit", "vegetable", "orchard", "pruning", "grafting", "nursery", "floriculture", "post-harvest", "postharvest", "horticultural", "plantation", "citrus"),
        _rule("forestry-wildlife", "Forestry, Rangeland & Wildlife", "forest", "forestry", "tree", "timber", "afforestation", "deforestation", "wildlife", "biodiversity", "rangeland", "watershed", "mangrove", "silviculture", "wood", "national park"),
        _rule("animal-livestock", "Livestock, Poultry & Fisheries", "livestock", "animal", "cattle", "buffalo", "sheep", "goat", "poultry", "dairy", "fishery", "fish", "veterinary", "breed", "feed", "milk", "meat", "apiculture"),
        _rule("agri-economics-extension", "Agricultural Economics & Extension", "farm", "farmer", "agricultural economics", "marketing", "credit", "extension", "rural", "subsidy", "price", "income", "cooperative", "land tenure", "policy", "supply chain"),
    ),
    "Anthropology": (
        _rule("social-cultural", "Social & Cultural Anthropology", "culture", "society", "social", "ethnography", "kinship", "family", "marriage", "religion", "ritual", "belief", "custom", "tradition", "community", "identity", "ethnic", "caste"),
        _rule("physical-biological", "Physical & Biological Anthropology", "human evolution", "evolution", "primate", "fossil", "hominid", "genetic", "race", "biological", "physical anthropology", "skeletal", "anatomy", "bipedalism"),
        _rule("archaeology", "Archaeology & Prehistory", "archaeology", "archaeological", "excavation", "artifact", "prehistoric", "neolithic", "paleolithic", "harappan", "indus valley", "ruins", "dating", "pottery", "site", "mesolithic"),
        _rule("linguistic", "Linguistic Anthropology", "language", "linguistic", "dialect", "communication", "symbol", "phonetic", "grammar", "speech", "sapir", "sociolinguistic", "semantics"),
        _rule("applied-development", "Applied Anthropology & Development", "applied anthropology", "development", "rural", "urban", "policy", "health", "education", "nongovernment", "indigenous", "change", "modernization", "globalization", "advocacy"),
        _rule("theory-methods", "Anthropological Theory & Methods", "theory", "method", "participant observation", "fieldwork", "ethnography", "functionalism", "structuralism", "evolutionism", "diffusionism", "research", "comparative method"),
    ),
    "Applied Mathematics": (
        _rule("calculus-analysis", "Calculus & Analysis", "calculus", "derivative", "integral", "limit", "continuity", "function", "series", "convergence", "differential", "partial derivative", "maxima", "minima", "integral", "asymptote"),
        _rule("linear-algebra", "Linear Algebra & Matrices", "matrix", "matrices", "determinant", "vector space", "eigen", "linear equation", "rank", "orthogonal", "basis", "transformation", "nullity", "diagonal"),
        _rule("differential-equations", "Differential Equations", "differential equation", "ode", "pde", "boundary value", "laplace", "fourier", "initial value", "order", "degree", "homogeneous", "exact equation"),
        _rule("numerical-methods", "Numerical Methods & Computation", "numerical", "iteration", "newton", "interpolation", "error", "approximation", "runge", "simpson", "trapezoid", "algorithm", "convergence", "gauss", "finite difference"),
        _rule("mechanics-modeling", "Mechanics, Modeling & Optimization", "force", "motion", "velocity", "acceleration", "projectile", "mechanics", "statics", "dynamics", "momentum", "energy", "model", "optimization", "graph", "network", "linear programming"),
        _rule("probability-statistics", "Probability & Statistics", "probability", "random variable", "distribution", "mean", "variance", "expectation", "hypothesis", "estimation", "correlation", "regression", "statistic", "normal distribution", "binomial"),
    ),
    "Arabic": (
        _rule("arabic-grammar", "Arabic Grammar (Nahw & Sarf)", "grammar", "syntax", "nahw", "sarf", "verb", "noun", "tense", "sentence", "morphology", "parsing", "pronoun", "preposition"),
        _rule("arabic-literature", "Arabic Poetry & Prose", "poet", "poetry", "prose", "novel", "story", "literature", "qasida", "adab", "short story", "drama"),
        _rule("arabic-translation", "Translation & Comprehension", "translation", "translate", "passage", "comprehension", "meaning", "read", "paragraph"),
        _rule("arabic-rhetoric", "Rhetoric, Prosody & Criticism", "rhetoric", "balagha", "metaphor", "simile", "criticism", "style", "prosody", "metre", "meter", "figure of speech"),
        _rule("arabic-culture-history", "Arabic Culture & Islamic Civilization", "islam", "quran", "hadith", "history", "culture", "caliph", "civilization", "arab", "literary history", "modern arab"),
    ),
    "Balochi": (
        _rule("balochi-poetry", "Balochi Poetry", "poet", "poetry", "verse", "ghazal", "meter", "epic", "ballad", "poem"),
        _rule("balochi-prose", "Balochi Prose & Fiction", "prose", "story", "novel", "essay", "biography", "fiction", "drama", "short story"),
        _rule("balochi-grammar", "Balochi Language & Grammar", "grammar", "language", "syntax", "verb", "noun", "tense", "dialect", "linguistic"),
        _rule("balochi-culture-history", "Balochi Culture, Folklore & History", "culture", "history", "tradition", "folklore", "tribe", "society", "baloch", "custom", "civilization"),
        _rule("balochi-translation", "Translation & Comprehension", "translation", "translate", "passage", "comprehension", "meaning"),
    ),
    "Botany": (
        _rule("plant-anatomy", "Plant Anatomy & Morphology", "tissue", "xylem", "phloem", "root", "stem", "leaf", "flower", "seed", "fruit", "anatomy", "morphology", "cell wall", "chloroplast", "stomata", "epidermis", "meristem"),
        _rule("plant-physiology", "Plant Physiology & Biochemistry", "photosynthesis", "respiration", "transpiration", "hormone", "enzyme", "water potential", "nutrient", "metabolism", "nitrogen", "pigment", "photoperiod", "dormancy", "osmosis", "mineral"),
        _rule("genetics-evolution", "Genetics & Evolution", "gene", "genetic", "dna", "rna", "chromosome", "mendel", "heredity", "codon", "mutation", "evolution", "allele", "dominant", "recessive", "cross", "genotype", "phenotype"),
        _rule("plant-diversity", "Plant Diversity & Taxonomy", "algae", "fungus", "fungi", "bryophyte", "pteridophyte", "gymnosperm", "angiosperm", "classification", "taxonomy", "family", "species", "genus", "bacteri", "virus", "lichen", "moss", "fern", "spirogyra", "club fungus"),
        _rule("ecology-environment", "Plant Ecology & Environment", "ecosystem", "ecology", "pollution", "environment", "biodiversity", "conservation", "community", "population", "biome", "climate", "soil", "water", "ecological"),
        _rule("plant-biotechnology", "Plant Biotechnology & Microbiology", "biotechnology", "tissue culture", "genetic engineering", "transgenic", "fermentation", "bioreactor", "antibiotic", "micropropagation", "clone", "microbiology", "culture"),
    ),
    "British History": (
        _rule("medieval-tudor", "Medieval Britain & Tudor Reformation", "magna carta", "parliament", "monarchy", "king", "baron", "feudal", "hundred years", "war of roses", "tudor", "henry", "church", "reformation", "medieval", "common law"),
        _rule("stuart-revolution", "Stuart Britain & Revolutionary Settlement", "stuart", "charles", "james", "cromwell", "commonwealth", "glorious revolution", "bill of rights", "puritan", "restoration", "oliver", "civil war", "levellers"),
        _rule("empire-industrial", "Empire, Industrial Revolution & Empire", "industrial revolution", "empire", "colonial", "colonies", "trade", "navigation", "american revolution", "india", "imperial", "victorian", "factory", "steam", "mercantilism"),
        _rule("parliament-constitution", "Parliament, Constitution & Reform", "parliament", "constitution", "constitutional", "prime minister", "cabinet", "party", "election", "reform act", "suffrage", "house of commons", "lords", "law", "democracy"),
        _rule("modern-britain", "Modern Britain, Wars & Europe", "world war", "winston churchill", "thatcher", "labour", "conservative", "welfare", "cold war", "european union", "brexit", "decolonization", "nato", "welfare state"),
        _rule("social-intellectual", "Social, Intellectual & Economic Change", "enlightenment", "scientific revolution", "religion", "society", "social", "literature", "reform", "women", "education", "population", "industrial", "urbanization", "poverty"),
    ),
    "Business Administration": (
        _rule("management-organization", "Management & Organizational Behaviour", "management", "organizational", "organization", "planning", "organizing", "leading", "controlling", "structure", "hierarchy", "delegation", "authority", "coordination", "manager", "leadership", "motivation"),
        _rule("marketing", "Marketing & Consumer Behaviour", "marketing", "product", "price", "promotion", "distribution", "consumer", "market segmentation", "brand", "advertising", "sales", "customer", "retail", "channel", "market research"),
        _rule("finance-accounting", "Finance & Accounting", "finance", "financial", "accounting", "budget", "capital", "investment", "profit", "ratio", "cash flow", "cost", "balance sheet", "break-even", "working capital"),
        _rule("human-resources", "Human Resource Management", "human resource", "recruitment", "selection", "training", "performance appraisal", "compensation", "employee", "stress", "conflict", "team", "staffing", "human resource management", "career"),
        _rule("operations-quality", "Operations, Supply Chain & Quality", "operation", "production", "inventory", "supply chain", "quality", "tqm", "six sigma", "logistics", "capacity", "forecast", "project management", "process", "lean", "manufacturing"),
        _rule("strategy-ethics", "Strategy, Business Environment & Ethics", "strategy", "strategic", "swot", "competitive", "business environment", "entrepreneur", "ethics", "corporate social responsibility", "csr", "globalization", "change management", "risk", "decision making"),
    ),
    "Chemistry": (
        _rule("physical-chemistry", "Physical Chemistry", "thermodynamic", "kinetic", "equilibrium", "electrochemistry", "solution", "colligative", "gas law", "phase", "chemical equilibrium", "rate", "energy", "enthalpy", "ph", "acid", "base", "buffer", "thermochemistry"),
        _rule("organic-chemistry", "Organic Chemistry", "organic", "alkane", "alkene", "alkyne", "alcohol", "aldehyde", "ketone", "acid derivative", "amine", "benzene", "aromatic", "polymer", "reaction mechanism", "isomer", "stereochemistry", "ester", "phenol"),
        _rule("inorganic-chemistry", "Inorganic & Coordination Chemistry", "inorganic", "periodic", "transition", "metal", "coordination", "complex", "bonding", "molecular orbital", "crystal", "sodium", "halogen", "noble gas", "metallurgy", "oxidation", "ligand", "lanthanide"),
        _rule("analytical-instrumental", "Analytical & Instrumental Techniques", "analytical", "titration", "spectroscopy", "spectroscopic", "chromatography", "electroanalysis", "gravimetric", "nmr", "mass spectrometry", "uv", "infrared", "flame test", "quantitative", "qualitative"),
        _rule("biochemistry", "Biochemistry", "biochemistry", "carbohydrate", "protein", "enzyme", "lipid", "nucleic acid", "amino acid", "vitamin", "metabolism", "hormone", "dna", "rna", "glucose", "fatty acid"),
        _rule("nuclear-industrial", "Nuclear, Industrial & Applied Chemistry", "nuclear", "radioactive", "isotope", "half-life", "fission", "fusion", "industrial chemistry", "fertilizer", "cement", "petroleum", "drug", "antibiotic", "polymer", "dye", "water treatment"),
    ),
    "Comparative Studies (NM)": (
        _rule("comparative-religion", "Comparative Religion & Scripture", "religion", "religious", "christianity", "islam", "hinduism", "buddhism", "judaism", "sikhism", "scripture", "god", "prophet", "faith", "bible", "quran", "veda", "gospel"),
        _rule("comparative-civilization", "Comparative Civilizations & Culture", "civilization", "culture", "society", "history", "west", "east", "renaissance", "modernity", "philosophy", "tradition", "heritage"),
        _rule("comparative-ethics", "Comparative Ethics & Values", "ethic", "ethical", "moral", "values", "human rights", "justice", "gender", "family", "religion and society", "tolerance", "pluralism"),
        _rule("comparative-politics-law", "Comparative Politics, Law & Ideology", "state", "law", "constitution", "democracy", "governance", "secularism", "ideology", "nationalism", "political system", "citizenship"),
    ),
    "Computer Science": (
        _rule("programming-data-structures", "Programming & Data Structures", "algorithm", "data structure", "array", "linked list", "stack", "queue", "tree", "graph", "sorting", "searching", "complexity", "big o", "recursion", "programming", "object-oriented", "oop", "pointer", "loop", "function"),
        _rule("databases", "Databases & Information Systems", "database", "sql", "normalization", "relational", "query", "index", "transaction", "acid", "er diagram", "dbms", "nosql", "mongodb", "entity", "primary key", "foreign key"),
        _rule("networking-security", "Networking & Information Security", "network", "tcp", "ip", "osi", "protocol", "http", "dns", "router", "lan", "wan", "security", "encryption", "firewall", "cyber", "authentication", "malware", "vpn", "wireless", "subnet"),
        _rule("os-architecture", "Operating Systems & Computer Architecture", "operating system", "process", "thread", "memory", "virtual memory", "scheduling", "deadlock", "cache", "cpu", "pipelining", "risc", "cisc", "file system", "assembly", "computer architecture", "interrupt", "paging"),
        _rule("software-engineering", "Software Engineering & Project Management", "software engineering", "requirement", "sdlc", "testing", "agile", "uml", "design pattern", "project management", "maintenance", "debugging", "version control", "waterfall", "scrum"),
        _rule("ai-data-science", "AI, Data Science & Emerging Technology", "artificial intelligence", "machine learning", "neural network", "expert system", "data mining", "big data", "cloud", "iot", "robotic", "natural language", "deep learning", "data science", "blockchain", "internet of things"),
        _rule("theory-discrete", "Theory of Computation & Discrete Mathematics", "automata", "turing", "formal language", "discrete", "boolean", "logic", "combinatorics", "number system", "binary", "graph theory", "np", "finite state", "regular expression", "context-free"),
    ),
    "Constitutional Law": (
        _rule("constitutional-principles", "Constitutional Principles & Supremacy", "constitution", "constitutional", "supremacy", "rule of law", "separation of powers", "fundamental rights", "due process", "judicial review", "sovereignty", "basic structure", "limited government"),
        _rule("legislature-executive", "Legislature, Executive & Legislation", "parliament", "legislature", "assembly", "president", "prime minister", "governor", "executive", "ordinance", "legislation", "amendment", "impeachment", "senate", "money bill", "cabinet"),
        _rule("judiciary", "Judiciary & Judicial Review", "judiciary", "supreme court", "high court", "court", "judge", "jurisdiction", "writ", "judicial", "appeal", "adjudication", "chief justice", "suo motu", "original jurisdiction"),
        _rule("federalism", "Federalism & Distribution of Powers", "federal", "federation", "province", "provincial", "local government", "distribution of powers", "concurrent list", "residuary", "autonomy", "council", "devolution", "intergovernmental"),
        _rule("fundamental-rights", "Fundamental Rights & Liberties", "fundamental right", "equality", "liberty", "freedom of speech", "expression", "religion", "minority", "life", "property", "arrest", "detention", "habeas corpus", "trial", "due process", "privacy"),
        _rule("constitutional-history-pakistan", "Constitutional History of Pakistan", "pakistan", "constitution of pakistan", "1973", "1956", "1962", "objective resolution", "islamic provisions", "majlis-e-shoora", "election commission", "eighteenth amendment", "seventeenth amendment", "articles"),
    ),
    "Criminology": (
        _rule("crime-theories", "Theories & Causes of Crime", "crime", "criminal", "theory", "strain", "labeling", "social control", "conflict", "differential association", "rational choice", "anomie", "positivist", "biological", "psychological", "sociological", "causation"),
        _rule("criminal-justice", "Criminal Justice System & Corrections", "police", "prosecution", "court", "prison", "correction", "juvenile", "sentencing", "probation", "parole", "justice system", "law enforcement", "punishment", "rehabilitation", "jail"),
        _rule("victimology", "Victimology & Victim Rights", "victim", "victimology", "victimization", "domestic violence", "women", "child", "trafficking", "harassment", "rape", "abuse", "compensation", "honor killing", "acid attack"),
        _rule("crime-types", "Types of Crime & Organized Crime", "murder", "theft", "robbery", "fraud", "corruption", "white collar", "organized crime", "cyber", "terrorism", "drug", "narcotic", "smuggling", "kidnapping", "gang", "money laundering", "homicide"),
        _rule("prevention-policing", "Crime Prevention & Policing", "prevention", "reintegration", "deterrence", "policing", "community", "surveillance", "cctv", "patrol", "community policing", "situational", "crime prevention", "reform", "rehabilitation"),
        _rule("deviance-social", "Deviance, Delinquency & Social Factors", "deviance", "social norm", "juvenile delinquency", "delinquency", "poverty", "unemployment", "urbanization", "family", "education", "media", "peer group", "social disorganization", "gang"),
    ),
    "Economics": (
        _rule("microeconomics", "Microeconomics & Market Structure", "demand", "supply", "elasticity", "utility", "consumer", "producer", "market", "price", "competition", "monopoly", "cost", "production", "factor", "wage", "rent", "profit", "oligopoly", "equilibrium"),
        _rule("macroeconomics", "Macroeconomics & Monetary Economics", "gdp", "national income", "inflation", "unemployment", "consumption", "investment", "multiplier", "fiscal", "monetary", "money", "bank", "interest", "aggregate demand", "business cycle", "balance of payments", "exchange rate"),
        _rule("development-growth", "Development, Growth & Poverty", "development", "growth", "poverty", "inequality", "human capital", "education", "health", "population", "planning", "harrod", "solow", "lewis", "sustainable", "capability", "human development", "gini"),
        _rule("international-trade", "International Trade & Finance", "trade", "tariff", "comparative advantage", "balance of payments", "exchange rate", "export", "import", "wto", "globalization", "foreign direct", "devaluation", "terms of trade", "protection", "dumping"),
        _rule("public-finance", "Public Finance & Taxation", "public finance", "tax", "taxation", "budget", "deficit", "debt", "government expenditure", "subsidy", "fiscal policy", "revenue", "zakat", "welfare", "public goods", "taxation"),
        _rule("pakistan-economy", "Pakistan Economy & Planning", "pakistan", "imf", "agriculture", "industry", "energy", "circular debt", "remittance", "textile", "cpec", "inflation", "planning commission", "economic survey", "trade policy", "budget"),
        _rule("economic-thought", "History of Economic Thought", "adam smith", "keynes", "keynesian", "marx", "classical", "neoclassical", "monetarist", "institutional", "economist", "theory of value", "physiocrat", "marginalist", "welfare economics"),
    ),
    "English Literature": (
        _rule("poetry", "Poetry", "poem", "poet", "poetry", "sonnet", "ode", "ballad", "epic", "meter", "rhyme", "metaphor", "shakespeare", "milton", "wordsworth", "keats", "yeats", "eliot", "browning", "donne", "blake", "spenser"),
        _rule("drama", "Drama & Theatre", "drama", "play", "tragedy", "comedy", "soliloquy", "shakespeare", "hamlet", "macbeth", "oedipus", "beckett", "miller", "character", "act", "scene", "theatre", "tragic hero", "dramatic"),
        _rule("novel-prose", "Novel, Fiction & Prose", "novel", "fiction", "prose", "character", "plot", "narrative", "dickens", "austen", "bronte", "hardy", "joyce", "woolf", "forster", "lawrence", "orwell", "gold", "passage", "novelist", "short story"),
        _rule("criticism-theory", "Literary Criticism & Theory", "criticism", "critical", "theory", "structuralism", "postmodern", "feminism", "psychoanalysis", "marxist", "new criticism", "postcolonial", "deconstruction", "mimetic", "aristotle", "poetics", "critic"),
        _rule("history-periods", "Literary History & Movements", "renaissance", "romantic", "romanticism", "victorian", "modern", "metaphysical", "elizabethan", "restoration", "neoclassical", "18th century", "19th century", "20th century", "movement", "age of", "imagism"),
        _rule("language-style", "Language, Style & Technique", "style", "diction", "imagery", "symbolism", "irony", "tone", "theme", "rhythm", "figure of speech", "rhetoric", "narrative technique", "point of view", "structure"),
    ),
    "Environmental Science": (
        _rule("ecosystems-ecology", "Ecosystems & Ecology", "ecosystem", "ecology", "biodiversity", "food chain", "food web", "habitat", "species", "population", "community", "biome", "succession", "energy flow", "ecological", "trophic"),
        _rule("pollution-waste", "Pollution & Waste Management", "pollution", "pollutant", "air quality", "water pollution", "soil pollution", "waste", "solid waste", "hazardous", "noise", "plastic", "sewage", "eutrophication", "heavy metal", "acid mine", "bioremediation"),
        _rule("climate-change", "Climate Change & Atmosphere", "climate change", "global warming", "greenhouse", "carbon", "emission", "ozone", "acid rain", "cop", "paris agreement", "temperature", "sea level", "mitigation", "adaptation", "carbon footprint"),
        _rule("water-land-resources", "Water, Soil & Land Resources", "water", "groundwater", "aquifer", "watershed", "forest", "deforestation", "soil erosion", "land degradation", "desertification", "mining", "resource", "conservation", "wetland"),
        _rule("energy-environment", "Energy & Renewable Resources", "energy", "renewable", "solar", "wind", "hydro", "nuclear", "fossil fuel", "coal", "biomass", "geothermal", "efficiency", "alternative energy", "photovoltaic"),
        _rule("health-policy", "Environmental Health, Law & Policy", "health", "toxic", "pesticide", "climate policy", "environmental impact", "eia", "sustainability", "environmental law", "governance", "conservation", "sdg", "environmental management", "risk assessment"),
    ),
    "European History": (
        _rule("french-revolution", "French Revolution & Napoleon", "french revolution", "bastille", "napoleon", "enlightenment", "philosopher", "jacobin", "estates general", "declaration of rights", "liberty", "equality", "revolutionary", "robespierre", "napoleonic"),
        _rule("renaissance-reformation", "Renaissance & Reformation", "renaissance", "humanism", "reformation", "luther", "calvin", "counter-reformation", "printing", "italy", "florence", "medici", "protestant", "catholic", "erasmus", "indulgence"),
        _rule("industrial-revolution", "Industrial Revolution & Social Change", "industrial revolution", "factory", "capitalism", "steam", "railway", "urbanization", "proletariat", "socialism", "marx", "trade union", "bourgeoisie", "industrialization", "luddite"),
        _rule("world-wars", "World Wars & Totalitarianism", "first world war", "second world war", "world war", "hitler", "nazi", "fascism", "mussolini", "lenin", "stalin", "bolshevik", "treaty of versailles", "holocaust", "allied", "central powers", "blitzkrieg"),
        _rule("cold-war-europe", "Cold War & European Integration", "cold war", "soviet", "nato", "warsaw", "berlin", "truman", "containment", "gorbachev", "iron curtain", "cuban", "vietnam", "detente", "european union", "maastricht", "perestroika"),
        _rule("nationalism-unification", "Nationalism, Unification & Ideologies", "nationalism", "unification", "italy", "germany", "bismarck", "cavour", "garibaldi", "nation state", "conservatism", "liberalism", "revolution of 1848", "congress of vienna", "metternich"),
    ),
    "Gender Studies": (
        _rule("gender-theory", "Gender Theory & Feminism", "gender", "sex", "feminism", "feminist", "patriarchy", "masculinity", "social construction", "queer", "intersectionality", "wave", "theory", "woman", "women", "femininity", "gender equality"),
        _rule("rights-law", "Women's Rights & Law", "right", "law", "equality", "discrimination", "harassment", "constitution", "convention", "cedaw", "domestic violence", "protection", "legal", "suffrage", "honor killing", "inheritance", "marriage law"),
        _rule("economy-work", "Women, Work & Economy", "work", "labour", "labor", "employment", "wage", "economy", "entrepreneur", "income", "agriculture", "informal", "glass ceiling", "care work", "poverty", "economic participation", "gender gap"),
        _rule("education-health", "Gender, Education & Health", "education", "literacy", "school", "health", "reproductive", "maternal", "nutrition", "sanitation", "mental health", "hiv", "infant", "mortality", "girls"),
        _rule("politics-governance", "Women in Politics & Governance", "politics", "political", "representation", "parliament", "vote", "voting", "quota", "leadership", "governance", "state", "policy", "political participation", "women movement", "reservation"),
        _rule("culture-media", "Gender, Culture & Media", "culture", "cultural", "media", "religion", "tradition", "family", "marriage", "honor", "art", "literature", "stereotype", "identity", "socialization", "portrayal", "advertising"),
    ),
    "Geography": (
        _rule("physical", "Physical Geography", "climate", "weather", "temperature", "rainfall", "river", "mountain", "plateau", "plain", "earthquake", "volcano", "landform", "glacier", "erosion", "soil", "ocean", "monsoon", "tectonic"),
        _rule("human", "Human Geography & Population", "population", "migration", "urban", "rural", "settlement", "urbanization", "demography", "race", "ethnic", "culture", "language", "religion", "health", "education", "density", "fertility"),
        _rule("economic", "Economic Geography & Resources", "agriculture", "industry", "trade", "transport", "resource", "energy", "mineral", "forest", "fishery", "manufacturing", "tourism", "market", "economy", "industrial location"),
        _rule("cartography", "Cartography, GIS & Techniques", "map", "scale", "projection", "latitude", "longitude", "remote sensing", "gis", "aerial", "survey", "topographic", "contour", "coordinate", "cartography", "mapping"),
        _rule("regional-pakistan", "Regional Geography & Pakistan", "pakistan", "indus", "punjab", "sindh", "balochistan", "khyber", "gilgit", "kashmir", "thar", "south asia", "china", "central asia", "middle east", "regional", "port"),
        _rule("environmental", "Environmental Geography & Hazards", "environment", "ecosystem", "pollution", "deforestation", "desertification", "flood", "drought", "water", "conservation", "climate change", "natural hazard", "cyclone", "disaster"),
    ),
    "Geology": (
        _rule("mineralogy-petrology", "Mineralogy & Petrology", "mineral", "petrology", "igneous", "sedimentary", "metamorphic", "rock", "magma", "crystal", "silicate", "feldspar", "quartz", "basalt", "granite", "mica", "petrography", "texture"),
        _rule("structural-tectonics", "Structural Geology & Plate Tectonics", "fold", "fault", "earthquake", "seismic", "plate tectonics", "tectonic", "stress", "strain", "joint", "anticline", "syncline", "basin", "mountain", "subduction", "rift"),
        _rule("stratigraphy-paleontology", "Stratigraphy & Paleontology", "stratigraphy", "fossil", "paleontology", "geological time", "era", "period", "cretaceous", "jurassic", "tertiary", "sedimentation", "unconformity", "trilobite", "ammonite", "correlation"),
        _rule("economic-geology", "Economic Geology & Energy Resources", "ore", "mineral deposit", "coal", "petroleum", "oil", "gas", "groundwater", "mining", "hydrocarbon", "economic mineral", "gypsum", "limestone", "chromite", "reservoir", "source rock"),
        _rule("geomorphology-hydrology", "Geomorphology & Hydrology", "geomorphology", "river", "erosion", "weathering", "glacier", "landform", "drainage", "groundwater", "aquifer", "hydrology", "coastal", "desert", "karst", "fluvial"),
        _rule("engineering-environmental", "Engineering & Environmental Geology", "engineering geology", "slope", "landslide", "dam", "tunnel", "foundation", "hazard", "environmental geology", "waste", "pollution", "geothermal", "seismic hazard", "geotechnical"),
    ),
    "Governance & Public Policies": (
        _rule("governance-theory", "Governance Theory & Good Governance", "governance", "good governance", "transparency", "accountability", "rule of law", "participation", "responsiveness", "equity", "effectiveness", "public administration", "efficiency", "consensus"),
        _rule("policy-process", "Public Policy Process & Analysis", "public policy", "policy formulation", "implementation", "evaluation", "agenda setting", "decision making", "policy cycle", "analysis", "model", "bureaucracy", "policy analysis", "policy design", "monitoring"),
        _rule("institutions-civil-service", "Institutions & Civil Service Reform", "institution", "civil service", "bureaucracy", "public sector", "administrative", "reform", "capacity", "decentralization", "bureaucratic", "state", "administrative reform", "civil servant"),
        _rule("accountability-corruption", "Accountability, Transparency & Anti-Corruption", "accountability", "corruption", "transparency", "right to information", "audit", "ombudsman", "nepotism", "malpractice", "integrity", "whistleblower", "anti-corruption", "rent-seeking"),
        _rule("federalism-local", "Federalism, Devolution & Local Governance", "federalism", "federal", "province", "local government", "devolution", "decentralization", "district", "municipal", "autonomy", "intergovernmental", "fiscal decentralization", "local body"),
        _rule("policy-sectors", "Sectoral Public Policies", "education", "health", "energy", "water", "agriculture", "economy", "environment", "housing", "transport", "social policy", "public service", "poverty", "welfare", "population", "labour"),
        _rule("digital-e-governance", "E-Governance & Digital Service Delivery", "e-governance", "digital", "ict", "technology", "online", "service delivery", "smart", "data", "cyber", "innovation", "e-government", "digitalization", "automation"),
    ),
    "History of Pakistan & India": (
        _rule("ancient-india", "Ancient India & Indus Valley", "indus valley", "harappa", "mohenjo", "vedic", "maurya", "gupta", "ashoka", "buddhist", "ancient", "arya", "dravidian", "sanskrit", "buddhism", "jainism"),
        _rule("medieval-india", "Medieval India & Mughal Rule", "delhi sultanate", "mughal", "akbar", "aurangzeb", "babur", "rajput", "maratha", "sufi", "bhakti", "mansabdari", "shah jahan", "tughlaq", "slave dynasty", "jahangir", "humayun"),
        _rule("british-raj", "British Rule & Colonial Administration", "east india company", "british", "colonial", "1857", "revolt", "mutiny", "viceroy", "raj", "zamindar", "permanent settlement", "dyarchy", "montagu", "reform", "colonialism", "partition of bengal"),
        _rule("freedom-movement", "Freedom Movement & Creation of Pakistan", "muslim league", "congress", "jinnah", "gandhi", "nehru", "iqbal", "sir syed", "partition", "pakistan movement", "khilafat", "lahore resolution", "quit india", "non-cooperation", "two nation", "pakistan resolution", "simla"),
        _rule("post-independence-pakistan", "Post-Independence Pakistan", "pakistan", "constitution", "ayub", "bhutto", "zia", "musharraf", "east pakistan", "bangladesh", "1971", "nuclear", "afghan", "election", "military", "pakistan affairs", "nawaz", "benazir"),
        _rule("post-independence-india", "Post-Independence India", "india", "nehru", "indira", "emergency", "bjp", "congress", "kashmir", "language", "states reorganisation", "economy", "liberalization", "partition", "gandhi", "indian constitution"),
        _rule("historiography-sources", "Historiography & Sources", "historian", "historiography", "source", "inscription", "coin", "chronicle", "archive", "interpretation", "travelogue", "al-beruni", "evidence", "manuscript", "epigraphy"),
    ),
    "History of USA": (
        _rule("colonial-early", "Colonial America & Independence", "colony", "colonial", "jamestown", "pilgrim", "puritan", "independence", "declaration of independence", "constitution", "federalist", "boston", "revolution", "1776", "british", "taxation without representation", "mayflower"),
        _rule("civil-war-reconstruction", "Civil War & Reconstruction", "civil war", "lincoln", "slavery", "abolition", "confederate", "union", "secession", "reconstruction", "emancipation", "13th amendment", "gettysburg", "plantation", "slave", "ku klux"),
        _rule("industrial-progressivism", "Industrialization & Progressive Era", "industrial", "railroad", "monopoly", "gilded age", "progressive", "reform", "roosevelt", "immigration", "urbanization", "labor", "trust", "steel", "carnegie", "rockefeller", "populist"),
        _rule("world-wars-foreign", "World Wars, Cold War & Foreign Policy", "world war", "wilson", "roosevelt", "truman", "cold war", "containment", "nato", "vietnam", "korea", "cuba", "detente", "tonkin", "marshall plan", "war on terror", "afpak", "pressler", "foreign policy"),
        _rule("civil-rights-society", "Civil Rights, Depression & Society", "civil rights", "martin luther", "segregation", "african american", "women", "suffrage", "great depression", "new deal", "welfare", "immigration", "multicultural", "black power", "brown", "voting rights"),
        _rule("constitution-government", "Constitution & Government Institutions", "constitution", "congress", "senate", "house", "president", "supreme court", "amendment", "federalism", "election", "democracy", "electoral college", "checks and balances", "bill of rights", "impeachment"),
        _rule("modern-america", "Modern America & Contemporary Issues", "reagan", "clinton", "bush", "obama", "trump", "financial crisis", "9/11", "terrorism", "economy", "wall street", "healthcare", "immigration", "china", "sunshine state", "early voting"),
    ),
    "International Law": (
        _rule("sources", "Sources & Principles of International Law", "source", "treaty", "convention", "custom", "customary", "jus cogens", "general principle", "opinio juris", "vienna convention", "ratification", "reservation", "soft law", "codification"),
        _rule("states-territory", "States, Territory & Jurisdiction", "state", "sovereignty", "territory", "recognition", "self-determination", "succession", "jurisdiction", "border", "boundary", "nationality", "diplomatic", "extradition", "asylum", "stateless"),
        _rule("war-humanitarian", "Law of War & Humanitarian Law", "war", "armed conflict", "humanitarian", "geneva", "red cross", "prisoner", "combatant", "proportionality", "distinction", "war crime", "aggression", "neutrality", "occupation", "ihl"),
        _rule("international-organizations", "International Organizations & Courts", "united nations", "security council", "general assembly", "icj", "international court", "wto", "imf", "world bank", "oic", "sco", "regional organization", "charter", "peacekeeping", "icc"),
        _rule("human-rights", "Human Rights & Refugee Law", "human rights", "universal declaration", "iccpr", "icescr", "refugee", "asylum", "genocide", "torture", "slavery", "discrimination", "women", "child", "minority", "1967 protocol", "non-refoulement"),
        _rule("international-criminal", "International Criminal Law & Terrorism", "international criminal", "criminal court", "rome statute", "genocide", "crime against humanity", "war crime", "extradition", "terrorism", "jurisdiction", "universal jurisdiction", "state responsibility"),
        _rule("economic-environmental", "Economic, Maritime & Environmental Law", "trade", "wto", "investment", "arbitration", "maritime", "law of the sea", "environment", "climate", "sustainable", "fisheries", "outer space", "unclos", "continental shelf", "customs"),
    ),
    "International Relations": (
        _rule("theories", "Theories of International Relations", "theory", "realism", "idealism", "liberalism", "constructivism", "neorealism", "neo-liberal", "balance of power", "anarchy", "systemic", "marxist", "feminist", "english school", "levels of analysis"),
        _rule("foreign-policy", "Foreign Policy & Diplomacy", "foreign policy", "national interest", "diplomacy", "decision making", "bureaucracy", "domestic", "leadership", "public opinion", "strategy", "security", "diplomatic", "treaty", "summit"),
        _rule("international-security", "International Security & Conflict", "security", "war", "conflict", "deterrence", "terrorism", "nuclear", "proliferation", "alliance", "nato", "arms control", "peacekeeping", "hybrid", "cyber", "peace", "conflict resolution"),
        _rule("ipe", "International Political Economy", "political economy", "trade", "globalization", "multinational", "wto", "imf", "world bank", "aid", "debt", "development", "neoliberalism", "regionalism", "dependency", "sanctions"),
        _rule("organizations", "International & Regional Organizations", "united nations", "un", "security council", "oic", "saudi", "iran", "china", "india", "european union", "asean", "sco", "brics", "g20", "saarc", "world bank", "imf"),
        _rule("pakistan-relations", "Pakistan's Foreign Relations", "pakistan", "kashmir", "india", "china", "afghanistan", "united states", "usa", "saudi", "iran", "turkey", "russia", "war on terror", "cpec", "islamabad", "foreign relations", "strategic"),
        _rule("global-governance", "Global Governance & Transnational Issues", "climate", "environment", "migration", "refugee", "human rights", "global governance", "poverty", "health", "pandemic", "sustainable development", "water", "energy", "global commons", "humanitarian"),
    ),
    "Islamic History & Culture": (
        _rule("prophet-era", "Pre-Islamic Era & Life of the Prophet", "jahili", "pre-islamic", "makkah", "mecca", "madinah", "medina", "hijra", "prophet muhammad", "seerah", "migration", "ghazwa", "badr", "uhud", "khandaq", "treaty", "constitution of medina"),
        _rule("rashidun-umayyad", "Rashidun & Umayyad Caliphates", "rashidun", "abu bakr", "umar", "uthman", "ali", "caliphate", "umayyad", "muawiya", "damascus", "kharaj", "arabization", "conquest", "syria", "persia", "abd al-malik"),
        _rule("abbasid-golden-age", "Abbasid Caliphate & Islamic Golden Age", "abbasid", "baghdad", "harun", "mamun", "islamic golden", "bayt al-hikma", "translation", "science", "mathematics", "medicine", "philosophy", "algebra", "ibn sina", "al-khwarizmi"),
        _rule("spain-ottoman", "Muslim Spain, Crusades & Ottoman Empire", "spain", "andalusia", "cordoba", "ottoman", "turkey", "constantinople", "suleiman", "seljuk", "mongol", "crusade", "salahuddin", "fatimid", "egypt", "granada", "pasha"),
        _rule("muslim-india", "Muslim Rule in India & Sufism", "muslim india", "delhi sultanate", "mughal", "akbar", "aurangzeb", "shah wali", "sufism", "chishti", "sindh", "muhammad bin qasim", "ghaznavi", "ghori", "sufi", "madrasa"),
        _rule("culture-art", "Culture, Art & Architecture", "architecture", "mosque", "calligraphy", "literature", "poetry", "art", "miniature", "dome", "minaret", "fort", "garden", "music", "culture", "archaeology", "manuscript"),
        _rule("institutions-economy", "Institutions, Economy & Society", "administration", "institution", "diwan", "iqt", "tax", "jizya", "kharaj", "trade", "economy", "society", "education", "madrasa", "scholar", "women", "urban", "agriculture"),
    ),
    "Journalism & Mass Communication": (
        _rule("journalism-principles", "Journalism Principles & Reporting", "journalism", "journalist", "news", "reporting", "news value", "objectivity", "ethics", "press", "media freedom", "accuracy", "fairness", "source", "interview", "5ws", "lead", "beat"),
        _rule("media-theories", "Media Theories & Effects", "theory", "normative", "authoritarian", "libertarian", "social responsibility", "soviet", "development media", "agenda setting", "framing", "gatekeeping", "uses and gratifications", "cultivation", "spiral of silence", "media effects"),
        _rule("print-electronic", "Print, Radio & Television", "newspaper", "magazine", "press", "radio", "television", "broadcast", "print", "editor", "circulation", "advertising", "newsroom", "feature", "column", "headline", "editorial"),
        _rule("digital-social", "Digital Media & Social Media", "social media", "digital", "internet", "online", "facebook", "twitter", "platform", "fake news", "misinformation", "cyber", "podcast", "blog", "convergence", "mobile", "algorithm"),
        _rule("pr-advertising", "Public Relations & Advertising", "public relations", "advertising", "propaganda", "campaign", "brand", "publicity", "corporate communication", "crisis communication", "persuasion", "audience", "pr", "copywriting", "media planning"),
        _rule("media-law-ethics", "Media Law & Ethics", "law", "ethics", "defamation", "libel", "slander", "right to information", "pemra", "press council", "privacy", "censorship", "freedom of expression", "code of conduct", "copyright"),
        _rule("development-communication", "Development & Health Communication", "development communication", "health communication", "social change", "rural", "community media", "advocacy", "behavior change", "public service", "social marketing", "extension", "campaign"),
    ),
    "Law": (
        _rule("jurisprudence", "Jurisprudence & Legal Theory", "jurisprudence", "legal theory", "natural law", "positive law", "legal positivism", "kelsen", "hart", "austin", "realism", "justice", "right", "duty", "person", "salmond", "ownership"),
        _rule("contract-torts", "Law of Contract & Torts", "contract", "offer", "acceptance", "consideration", "capacity", "consent", "breach", "damages", "tort", "negligence", "defamation", "liability", "remedy", "nuisance", "vicarious"),
        _rule("criminal-law", "Criminal Law & Procedure", "crime", "criminal", "offence", "murder", "theft", "mens rea", "actus reus", "intention", "punishment", "qisas", "diyat", "hudud", "arrest", "bail", "evidence", "confession", "criminal procedure"),
        _rule("constitutional", "Constitutional Law", "constitution", "fundamental right", "parliament", "court", "president", "prime minister", "federalism", "amendment", "writ", "judicial review", "supremacy", "legislature", "jurisdiction"),
        _rule("property-family", "Property, Family & Personal Law", "property", "ownership", "possession", "transfer", "gift", "waqf", "inheritance", "family", "marriage", "divorce", "maintenance", "guardian", "custody", "pre-emption", "easement"),
        _rule("commercial", "Commercial & Corporate Law", "company", "partnership", "contract", "sale of goods", "negotiable instrument", "banking", "insolvency", "share", "director", "competition", "consumer", "tax", "arbitration", "insurance"),
        _rule("international", "Public International Law", "international", "treaty", "united nations", "human rights", "war", "diplomatic", "territory", "extradition", "refugee", "wto", "sovereignty", "recognition"),
    ),
    "Mercantile Law": (
        _rule("contract-special", "Contract & Special Contracts", "contract", "offer", "acceptance", "consideration", "indemnity", "guarantee", "bailment", "pledge", "agency", "sale of goods", "partnership", "minor", "breach", "damages"),
        _rule("company-law", "Company Law", "company", "incorporation", "memorandum", "articles", "share", "director", "meeting", "winding up", "audit", "dividend", "prospectus", "lifting corporate veil", "shareholder", "board"),
        _rule("negotiable-banking", "Negotiable Instruments & Banking", "negotiable instrument", "cheque", "check", "bill of exchange", "promissory note", "endorsement", "holder in due course", "banking", "letter of credit", "loan", "security", "dishonour", "crossing"),
        _rule("labour-law", "Labour & Industrial Law", "labour", "labor", "worker", "workman", "wages", "trade union", "strike", "lockout", "industrial dispute", "compensation", "factory", "employment", "social security", "collective bargaining"),
        _rule("insolvency-consumer-tax", "Insolvency, Carriage, Insurance & Tax", "insolvency", "bankrupt", "liquidation", "consumer", "carriage", "insurance", "sales tax", "income tax", "customs", "taxation", "competition", "marine insurance", "carrier"),
        _rule("arbitration-dispute", "Arbitration & Dispute Resolution", "arbitration", "mediation", "conciliation", "dispute", "tribunal", "award", "jurisdiction", "litigation", "alternative dispute", "arbitrator", "enforcement"),
    ),
    "Muslim Law & Jurisprudence": (
        _rule("sources-usul", "Sources of Islamic Law (Usul al-Fiqh)", "usul", "source", "quran", "qur'an", "sunnah", "hadith", "ijma", "qiyas", "istihsan", "maslahah", "ijtihad", "taqlid", "madhhab", "shariah", "sharia", "istishab", "urf"),
        _rule("family-law", "Muslim Family Law", "marriage", "nikah", "dower", "mahr", "divorce", "talaq", "khula", "iddat", "maintenance", "guardian", "wali", "custody", "inheritance", "succession", "will", "muslim family law"),
        _rule("transactions-property", "Transactions, Property & Waqf", "sale", "contract", "riba", "interest", "gharar", "partnership", "mudarabah", "musharakah", "ijarah", "waqf", "gift", "hiba", "property", "ownership", "pre-emption", "takaful"),
        _rule("criminal-hudud", "Islamic Criminal Law (Hudud & Qisas)", "crime", "hadd", "hudud", "qisas", "diyat", "theft", "sariqa", "zina", "qadhf", "apostasy", "punishment", "tazir", "blood money", "evidence", "witness", "hirabah"),
        _rule("jurisprudence-theory", "Islamic Jurisprudence & Legal Maxims", "jurisprudence", "fiqh", "legal theory", "maqasid", "maslahah", "qawaid", "maxim", "legal capacity", "ahliyyah", "ijtihad", "taqlid", "istihsan", "istishab", "custom", "qawaid fiqhiyyah"),
        _rule("constitutional-admin", "Islamic Constitutional & Administrative Law", "caliphate", "khilafah", "state", "constitution", "shura", "accountability", "judiciary", "qadi", "hisbah", "governance", "citizenship", "minority", "jizya", "kharaj", "dhimmi", "bayt al-mal"),
        _rule("modern-challenges", "Modern Challenges & Codification", "modern", "reform", "codification", "muslim family law", "women", "human rights", "biomedical", "bioethics", "banking", "finance", "takaful", "globalization", "islamic banking", "fatwa"),
    ),
    "Pashto": (
        _rule("pashto-poetry", "Pashto Poetry", "poet", "poetry", "verse", "ghazal", "tapay", "meter", "poem", "qasida"),
        _rule("pashto-prose", "Pashto Prose & Fiction", "prose", "story", "novel", "essay", "literature", "fiction", "drama", "short story"),
        _rule("pashto-grammar", "Pashto Language & Grammar", "grammar", "syntax", "verb", "noun", "tense", "dialect", "language", "linguistic", "pronoun"),
        _rule("pashto-culture-history", "Pashto Culture, Folklore & History", "culture", "history", "tradition", "folklore", "tribe", "society", "pashtunwali", "custom", "pashtun"),
        _rule("pashto-translation", "Translation & Comprehension", "translation", "translate", "passage", "comprehension", "meaning"),
    ),
    "Persian": (
        _rule("persian-grammar", "Persian Grammar & Prosody", "grammar", "syntax", "verb", "noun", "tense", "prosody", "meter", "pronoun", "language", "linguistic"),
        _rule("persian-poetry", "Classical & Modern Persian Poetry", "poet", "poetry", "ghazal", "masnavi", "ruba", "hafiz", "saadi", "rumi", "firdausi", "poem", "verse"),
        _rule("persian-prose", "Persian Prose & Fiction", "prose", "story", "novel", "essay", "literature", "fiction", "drama", "short story"),
        _rule("persian-rhetoric", "Rhetoric, Style & Criticism", "rhetoric", "metaphor", "simile", "criticism", "style", "literary criticism", "figure of speech", "imagery"),
        _rule("persian-history-culture", "Persian History, Culture & Translation", "translation", "translate", "passage", "history", "culture", "civilization", "iran", "persian", "heritage"),
    ),
    "Philosophy": (
        _rule("ancient", "Ancient Philosophy", "socrates", "plato", "aristotle", "pre-socratic", "stoic", "epicurean", "sceptic", "ancient", "metaphysics", "forms", "virtue", "soul", "platonism", "epicurus"),
        _rule("epistemology-logic", "Epistemology & Logic", "epistemology", "knowledge", "truth", "belief", "justification", "scepticism", "rationalism", "empiricism", "logic", "syllogism", "induction", "deduction", "fallacy", "proposition"),
        _rule("metaphysics-ontology", "Metaphysics & Ontology", "metaphysics", "ontology", "reality", "being", "substance", "causality", "free will", "determinism", "mind", "body", "time", "space", "god", "existence", "consciousness"),
        _rule("ethics-politics", "Ethics & Political Philosophy", "ethics", "moral", "utilitarianism", "kant", "deontology", "virtue ethics", "justice", "rights", "liberty", "equality", "social contract", "state", "democracy", "political", "happiness"),
        _rule("modern-continental", "Modern & Contemporary Philosophy", "descartes", "hume", "kant", "hegel", "nietzsche", "existentialism", "phenomenology", "postmodern", "derrida", "foucault", "marx", "wittgenstein", "heidegger", "sartre", "analytic"),
        _rule("islamic-eastern", "Islamic & Eastern Philosophy", "islamic philosophy", "ibn sina", "al-ghazali", "averroes", "ibn rushd", "sufism", "mulla sadra", "eastern", "confucius", "buddha", "vedanta", "mysticism", "iqbal", "al-farabi", "tasawwuf"),
    ),
    "Physics": (
        _rule("mechanics-waves", "Mechanics, Waves & Oscillations", "force", "motion", "newton", "momentum", "work", "energy", "power", "oscillation", "wave", "sound", "gravity", "circular", "torque", "equilibrium", "friction", "elastic", "projectile", "pendulum"),
        _rule("thermodynamics", "Thermodynamics & Kinetic Theory", "thermodynamics", "heat", "temperature", "entropy", "thermodynamic", "carnot", "kinetic theory", "gas", "latent", "conduction", "convection", "radiation", "isothermal", "adiabatic", "enthalpy"),
        _rule("electromagnetism-optics", "Electromagnetism & Optics", "electric", "charge", "coulomb", "capacitor", "magnetic", "induction", "circuit", "ohm", "faraday", "maxwell", "electromagnetic", "light", "optic", "lens", "interference", "diffraction", "polarization", "resistor"),
        _rule("modern-quantum", "Modern & Quantum Physics", "quantum", "photoelectric", "planck", "bohr", "atom", "nucleus", "radioactive", "nuclear", "relativity", "einstein", "particle", "photon", "semiconductor", "laser", "superconduct", "de broglie", "fermi"),
        _rule("matter-properties", "Properties of Matter & Fluids", "fluid", "pressure", "density", "viscosity", "surface tension", "bernoulli", "elasticity", "stress", "strain", "solid", "matter", "plasma", "crystal", "buoyancy", "young modulus"),
        _rule("electronics-experimental", "Electronics, Instruments & Measurements", "diode", "transistor", "amplifier", "circuit", "rectifier", "logic gate", "op-amp", "oscilloscope", "instrument", "measurement", "error", "experiment", "dc", "ac", "voltmeter", "galvanometer"),
    ),
    "Political Science": (
        _rule("political-theory", "Political Theory & Thinkers", "theory", "plato", "aristotle", "hobbes", "locke", "rousseau", "marx", "mill", "liberalism", "socialism", "conservatism", "nationalism", "ideology", "sovereignty", "state of nature", "social contract", "machiavelli"),
        _rule("comparative-politics", "Comparative Politics & Political Systems", "comparative", "constitution", "government", "executive", "legislature", "judiciary", "federal", "unitary", "democracy", "authoritarian", "totalitarian", "electoral", "party system", "parliamentary", "presidential"),
        _rule("political-process", "Political Process & Institutions", "state", "government", "parliament", "president", "prime minister", "cabinet", "bureaucracy", "election", "voting", "political party", "interest group", "civil society", "public opinion", "pressure group", "representation"),
        _rule("public-administration", "Public Administration & Policy", "administration", "bureaucracy", "policy", "public service", "budget", "planning", "accountability", "governance", "decentralization", "reform", "management", "civil service", "public policy"),
        _rule("international-politics", "International Relations & Foreign Policy", "international", "foreign policy", "united nations", "nato", "war", "peace", "diplomacy", "globalization", "security", "balance of power", "imperialism", "regional", "non-alignment", "oic"),
        _rule("pakistan-politics", "Politics of Pakistan", "pakistan", "constitution", "muslim league", "jinnah", "bhutto", "military", "election", "federalism", "provinces", "political parties", "1973", "democracy", "nawaz", "benazir", "musharraf", "judiciary"),
        _rule("political-thought-islam", "Islamic Political Thought", "islam", "islamic state", "khilafat", "shura", "iqbal", "mawdudi", "islamic political thought", "caliphate", "ummah", "theocracy", "shariah", "islamic system", "ijma"),
    ),
    "Psychology": (
        _rule("foundations-history", "Foundations & Schools of Psychology", "history", "school", "structuralism", "functionalism", "behaviorism", "psychoanalysis", "gestalt", "cognitive", "humanistic", "evolutionary", "theory", "pioneer", "wundt", "freud", "skinner"),
        _rule("biological", "Biological Basis of Behaviour", "brain", "nervous system", "neuron", "neurotransmitter", "hormone", "endocrine", "genetic", "heredity", "sleep", "sensation", "perception", "stress", "immune", "spinal cord", "cerebral"),
        _rule("learning-memory", "Learning, Memory & Motivation", "learning", "conditioning", "classical", "operant", "reinforcement", "memory", "encoding", "forgetting", "motivation", "emotion", "attachment", "observational", "punishment", "extinction", "recall"),
        _rule("cognition", "Cognition, Language & Intelligence", "cognition", "attention", "thinking", "problem solving", "decision", "language", "intelligence", "iq", "creativity", "reasoning", "concept", "perception", "problem-solving", "mental set"),
        _rule("personality-development", "Personality & Lifespan Development", "personality", "freud", "jung", "trait", "big five", "development", "child", "adolescence", "adult", "piaget", "erikson", "socialization", "self", "identity", "temperament", "attachment"),
        _rule("social-clinical", "Social & Clinical Psychology", "social psychology", "attitude", "conformity", "obedience", "group", "prejudice", "clinical", "abnormal", "anxiety", "depression", "schizophrenia", "therapy", "counseling", "dsm", "disorder", "phobia", "psychotherapy"),
        _rule("research-assessment", "Research Methods & Assessment", "research", "method", "experiment", "variable", "hypothesis", "sampling", "statistic", "test", "validity", "reliability", "psychometric", "assessment", "interview", "case study", "questionnaire", "correlation"),
    ),
    "Public Administration": (
        _rule("principles-theories", "Principles & Theories of Public Administration", "public administration", "theory", "wilson", "weber", "taylor", "fayol", "simon", "new public management", "bureaucracy", "principles", "posdcorb", "administration", "scientific management", "classical"),
        _rule("organization-management", "Organization & Management", "organization", "structure", "hierarchy", "span of control", "delegation", "centralization", "decentralization", "leadership", "motivation", "decision making", "communication", "coordination", "organizational behaviour", "management"),
        _rule("personnel-finance", "Personnel & Financial Administration", "personnel", "human resource", "civil service", "recruitment", "training", "promotion", "compensation", "budget", "financial administration", "audit", "accountability", "procurement", "pay", "performance appraisal"),
        _rule("public-policy", "Public Policy & Planning", "public policy", "formulation", "implementation", "evaluation", "policy analysis", "agenda", "planning", "decision", "model", "regulatory", "policy cycle", "development planning", "monitoring"),
        _rule("administrative-law-ethics", "Administrative Law & Ethics", "administrative law", "delegated legislation", "judicial review", "tribunal", "rule of law", "ethics", "corruption", "transparency", "accountability", "ombudsman", "right to information", "maladministration", "integrity"),
        _rule("governance-development", "Governance, Development & E-Governance", "governance", "development", "poverty", "social", "welfare", "ngos", "public private", "partnership", "e-governance", "digital", "citizen", "participation", "civil society", "sustainable"),
        _rule("pakistan-administration", "Public Administration in Pakistan", "pakistan", "civil service", "bureaucracy", "reform", "devolution", "local government", "provincial", "federal", "secretariat", "administration", "district", "tehsil", "pms", "establishment"),
    ),
    "Punjabi": (
        _rule("punjabi-poetry", "Punjabi Poetry & Sufi Tradition", "poet", "poetry", "verse", "ghazal", "sufi", "waris shah", "bulleh shah", "kafi", "poem", "meter"),
        _rule("punjabi-prose", "Punjabi Prose & Fiction", "prose", "story", "novel", "essay", "short story", "literature", "fiction", "drama"),
        _rule("punjabi-grammar", "Punjabi Language & Grammar", "grammar", "language", "syntax", "verb", "noun", "tense", "dialect", "linguistic", "pronoun"),
        _rule("punjabi-folklore", "Punjabi Folklore, Culture & History", "folklore", "culture", "tradition", "folk", "song", "society", "history", "heer", "punjab", "custom", "qissa"),
        _rule("punjabi-translation", "Translation & Comprehension", "translation", "translate", "passage", "comprehension", "meaning"),
    ),
    "Pure Mathematics": (
        _rule("algebra-analysis", "Algebra, Real Analysis & Complex Numbers", "group", "ring", "field", "algebra", "vector space", "polynomial", "complex number", "real analysis", "limit", "continuity", "series", "convergence", "uniform", "compactness", "metric"),
        _rule("calculus-multivariable", "Calculus & Multivariable Calculus", "derivative", "integral", "partial", "multiple integral", "line integral", "green", "stokes", "gauss", "jacobian", "maxima", "minima", "differential", "surface integral", "taylor"),
        _rule("linear-algebra", "Linear Algebra & Matrices", "matrix", "matrices", "determinant", "eigen", "linear transformation", "rank", "nullity", "basis", "orthogonal", "diagonalization", "vector", "linear system", "characteristic equation"),
        _rule("differential-equations", "Differential Equations", "differential equation", "ode", "pde", "laplace", "fourier", "wave equation", "heat equation", "boundary", "initial", "series solution", "homogeneous", "ordinary", "partial differential", "power series"),
        _rule("complex-topology", "Complex Analysis & Topology", "complex", "analytic", "residue", "contour", "cauchy", "riemann", "holomorphic", "topology", "metric space", "compact", "connected", "open set", "homeomorphism", "mapping", "integral theorem"),
        _rule("number-discrete", "Number Theory, Logic & Discrete Mathematics", "number theory", "prime", "divisibility", "congruence", "diophantine", "modular", "graph", "combinatoric", "boolean", "logic", "set", "relation", "permutation", "induction", "group theory"),
    ),
    "Sindhi": (
        _rule("sindhi-poetry", "Sindhi Poetry & Sufi Tradition", "poet", "poetry", "verse", "ghazal", "sufi", "shah latif", "poem", "meter", "bait"),
        _rule("sindhi-prose", "Sindhi Prose & Fiction", "prose", "story", "novel", "essay", "literature", "fiction", "drama", "short story"),
        _rule("sindhi-grammar", "Sindhi Language & Grammar", "grammar", "language", "syntax", "verb", "noun", "tense", "dialect", "linguistic", "pronoun"),
        _rule("sindhi-culture-history", "Sindhi Folklore, Culture & History", "folklore", "culture", "tradition", "folk", "society", "history", "sindh", "latif", "custom", "heritage"),
        _rule("sindhi-translation", "Translation & Comprehension", "translation", "translate", "passage", "comprehension", "meaning"),
    ),
    "Sociology": (
        _rule("theory", "Sociological Theory & Thinkers", "theory", "comte", "durkheim", "weber", "marx", "functional", "conflict", "symbolic interaction", "postmodern", "feminist", "positivism", "social action", "parsons", "merton"),
        _rule("culture-socialization", "Culture & Socialization", "culture", "socialization", "norm", "value", "identity", "language", "religion", "family", "education", "peer", "media", "tradition", "multicultural", "cultural", "sanction"),
        _rule("institutions", "Social Institutions", "family", "marriage", "kinship", "religion", "education", "economy", "polity", "state", "health", "institution", "gender", "social structure", "school", "household"),
        _rule("stratification", "Social Stratification & Inequality", "class", "stratification", "caste", "status", "mobility", "poverty", "inequality", "power", "wealth", "gender", "race", "ethnicity", "discrimination", "social exclusion", "elite"),
        _rule("change-development", "Social Change & Development", "social change", "development", "modernization", "urbanization", "globalization", "migration", "population", "social movement", "revolution", "collective behavior", "social policy", "industrialization", "social change"),
        _rule("research-methods", "Sociological Research Methods", "research", "method", "survey", "interview", "observation", "participant", "experiment", "sampling", "questionnaire", "statistic", "qualitative", "quantitative", "case study", "ethnography", "content analysis"),
        _rule("social-problems", "Social Problems & Deviance", "crime", "deviance", "juvenile", "drug", "suicide", "poverty", "unemployment", "population", "violence", "terrorism", "corruption", "urban problem", "environment", "delinquency", "prostitution", "beggary"),
    ),
    "Statistics": (
        _rule("descriptive", "Descriptive Statistics", "mean", "median", "mode", "dispersion", "variance", "standard deviation", "skewness", "kurtosis", "frequency distribution", "graph", "measure of central", "quartile", "histogram", "range", "average"),
        _rule("probability", "Probability & Probability Distributions", "probability", "random variable", "binomial", "poisson", "normal", "exponential", "distribution", "expectation", "moment", "generating function", "bayes", "conditional", "uniform", "hypergeometric", "density"),
        _rule("sampling-inference", "Sampling & Estimation", "sampling", "sample", "sampling distribution", "estimation", "estimator", "confidence interval", "unbiased", "standard error", "central limit", "point estimation", "interval", "sample size", "consistent"),
        _rule("hypothesis-testing", "Hypothesis Testing", "hypothesis", "test", "significance", "null hypothesis", "t-test", "z-test", "chi-square", "anova", "f-test", "p-value", "type i", "type ii", "power", "nonparametric", "goodness of fit"),
        _rule("regression-correlation", "Correlation & Regression", "regression", "correlation", "least squares", "linear regression", "multiple regression", "residual", "coefficient", "scatter", "least square", "logistic", "covariance", "dependence", "bivariate"),
        _rule("design-time-series", "Design of Experiments, Time Series & Quality", "experimental design", "randomization", "block", "factorial", "time series", "forecast", "trend", "seasonal", "moving average", "index number", "quality control", "spc", "control chart", "anova", "latin square"),
        _rule("multivariate-demography", "Multivariate Analysis & Vital Statistics", "multivariate", "principal component", "factor analysis", "discriminant", "cluster", "canonical", "index number", "demography", "vital statistics", "life table", "standardized", "dependency ratio"),
    ),
    "Town Planning & Urban Management": (
        _rule("planning-theory", "Urban Planning Theory & Plans", "urban planning", "planning", "master plan", "zoning", "land use", "garden city", "new town", "comprehensive plan", "smart growth", "sustainable urban", "le corbusier", "howard", "structure plan", "urban design"),
        _rule("housing-built", "Housing & Built Environment", "housing", "slum", "affordable housing", "building", "architecture", "apartment", "residential", "infrastructure", "construction", "building code", "heritage", "katchi abadi", "high-rise", "settlement"),
        _rule("transportation", "Transportation & Mobility", "transport", "traffic", "road", "transit", "public transport", "metro", "bus", "parking", "mobility", "pedestrian", "circulation", "highway", "traffic congestion", "mass transit", "brt"),
        _rule("urban-economy-finance", "Urban Economy & Municipal Finance", "urban economy", "municipal finance", "tax", "budget", "land market", "property tax", "public private", "investment", "employment", "industrial", "real estate", "land value", "revenue", "financing"),
        _rule("environment-infrastructure", "Environmental Infrastructure & Resilience", "water supply", "sanitation", "sewerage", "drainage", "solid waste", "flood", "drain", "pollution", "open space", "green space", "energy", "climate", "resilience", "waterlogging", "sewage"),
        _rule("governance-participation", "Urban Governance & Participation", "urban governance", "local government", "municipal", "city district", "decentralization", "participation", "community", "citizen", "institution", "capacity", "accountability", "devolution", "local body", "governance"),
        _rule("regional-pakistan", "Regional Planning, Urbanization & Pakistan", "regional planning", "peri-urban", "rural-urban", "pakistan", "karachi", "lahore", "islamabad", "punjab", "sindh", "urbanization", "population", "migration", "land", "urban sprawl", "metropolitan"),
    ),
    "Urdu Literature": (
        _rule("urdu-poetry", "Urdu Poetry & Ghazal", "poet", "poetry", "ghazal", "nazm", "marsiya", "qasida", "iqbal", "ghalib", "faiz", "mir", "poem", "verse", "ruba"),
        _rule("urdu-prose-fiction", "Urdu Novel, Short Story & Drama", "novel", "afsaana", "afsana", "short story", "fiction", "drama", "prem chand", "manto", "intizar", "prose", "character", "plot"),
        _rule("urdu-essay-criticism", "Urdu Essay & Literary Criticism", "essay", "criticism", "tanqeed", "maqala", "rhetoric", "style", "critic", "literary criticism", "article"),
        _rule("urdu-grammar", "Urdu Language & Grammar", "grammar", "syntax", "language", "verb", "noun", "tense", "linguistic", "pronoun", "qawaid", "dialect"),
        _rule("urdu-history-movements", "Literary History & Movements", "history", "movement", "progressive", "hali", "sir syed", "fort william", "delhi college", "romantic", "modern", "literary history", "renaissance"),
        _rule("urdu-translation", "Translation & Comprehension", "translation", "translate", "passage", "comprehension", "meaning", "paragraph"),
    ),
    "Zoology": (
        _rule("animal-diversity", "Animal Diversity & Classification", "protozoa", "porifera", "coelenterata", "platyhelminthes", "nematoda", "annelida", "arthropoda", "mollusca", "echinodermata", "vertebrate", "invertebrate", "classification", "taxonomy", "insect", "fish", "amphibian", "reptile", "bird", "mammal", "chordata"),
        _rule("cell-genetics", "Cell Biology, Genetics & Biochemistry", "cell", "organelle", "mitosis", "meiosis", "chromosome", "gene", "dna", "rna", "protein", "enzyme", "metabolism", "genetic", "mutation", "respiration", "photosynthesis", "nucleic acid", "atp"),
        _rule("animal-physiology", "Animal Physiology", "digestion", "circulation", "heart", "blood", "respiration", "excretion", "nervous", "brain", "hormone", "endocrine", "muscle", "skeleton", "reproduction", "embryo", "homeostasis", "kidney", "liver"),
        _rule("evolution-development", "Evolution, Embryology & Biotechnology", "evolution", "darwin", "natural selection", "speciation", "embryology", "development", "larva", "metamorphosis", "biotechnology", "cloning", "genetic engineering", "paleontology", "fossil", "biogeography"),
        _rule("ecology-behavior", "Ecology, Behaviour & Wildlife", "ecology", "ecosystem", "population", "community", "food web", "biodiversity", "conservation", "wildlife", "behavior", "instinct", "learning", "social", "parasite", "symbiosis", "habitat", "niche"),
        _rule("applied-parasitology", "Applied Zoology, Parasitology & Economic Zoology", "parasitology", "helminth", "malaria", "vector", "disease", "poultry", "fishery", "apiculture", "sericulture", "wildlife management", "pest", "pesticide", "livestock", "animal husbandry", "protozoan", "worm"),
    ),
}


def canonical_subject_list() -> list[str]:
    titles = [subject["title"] for subject in list_all_subjects()]
    for extra in ("Comparative Studies (NM)",):
        if extra not in titles:
            titles.append(extra)
    return titles


SUBJECT_KEYS: dict[str, str] = {
    title: _subject_key(title) for title in canonical_subject_list()
}

# Validate taxonomy coverage at import time so a missing subject is loud.
_missing_topics = [title for title in canonical_subject_list() if title not in SUBJECT_TOPICS]
if _missing_topics:
    raise RuntimeError(f"Missing topic taxonomy for subjects: {_missing_topics}")


def subject_key(title: str) -> str:
    return SUBJECT_KEYS.get(title) or _subject_key(title)


def topic_id_for(canonical_subject: str, topic_slug: str) -> str:
    return f"{subject_key(canonical_subject)}:{topic_slug}"


def list_topics(canonical_subject: str) -> list[dict]:
    return [
        {"id": topic_id_for(canonical_subject, rule.id), "slug": rule.id, "title": rule.title}
        for rule in SUBJECT_TOPICS.get(canonical_subject, ())
    ]


def find_topic(canonical_subject: str, topic_id: str) -> TopicRule | None:
    prefix = subject_key(canonical_subject) + ":"
    if not isinstance(topic_id, str) or not topic_id.startswith(prefix):
        return None
    slug = topic_id[len(prefix) :]
    for rule in SUBJECT_TOPICS.get(canonical_subject, ()):
        if rule.id == slug:
            return rule
    return None


def tag_with_code(canonical_subject: str, text: str, options: list[str] | None = None) -> TagResult | None:
    rules = SUBJECT_TOPICS.get(canonical_subject)
    if not rules:
        return None
    content = text or ""
    if options:
        content = content + "\n" + " ".join(options)
    if not content.strip():
        return None
    best: TagResult | None = None
    for rule in rules:
        matches = rule.pattern.findall(content)
        if not matches:
            continue
        score = len(matches)
        # Prefer the earliest specific topic on ties; keep first match terms.
        if best is None or score > best.score:
            terms = tuple(dict.fromkeys(match.lower() for match in matches))[:5]
            best = TagResult(
                topic_id=topic_id_for(canonical_subject, rule.id),
                topic_title=rule.title,
                score=score,
                matched_terms=terms,
            )
    return best
