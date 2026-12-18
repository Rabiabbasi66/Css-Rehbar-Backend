"""Seed content for the MongoDB curriculum collection.

Mirrors the sample curriculum that previously shipped in the frontend service.
Run `python -m scripts.seed_curriculum` from /backend to load or refresh it.
"""

CURRICULUM_SEED_KEY = "default-curriculum"

CURRICULUM_SEED = [
    {
        "id": "pakistan-affairs",
        "code": "CE-05",
        "title": "Pakistan Affairs",
        "topics": [
            {
                "id": "pa-constitutional",
                "title": "Constitutional Evolution & 1973 Constitution",
                "lessons": [
                    {
                        "id": "pa-lesson-1",
                        "title": "From Objectives Resolution (1949) to the 1973 Constitution",
                        "duration": "18 min read",
                        "summary": (
                            "Traces Pakistan’s constitutional milestones: the 1949 Objectives Resolution, "
                            "1956 parliamentary republic, 1962 presidential system, and the consensus 1973 Constitution."
                        ),
                        "keyPoints": [
                            "Objectives Resolution (March 1949) laid down sovereignty, federalism, and fundamental rights principles.",
                            "The 1973 Constitution established a bicameral parliament (National Assembly & Senate) to balance provincial representation.",
                            "The 18th Amendment (2010) abolished the Concurrent Legislative List and strengthened provincial autonomy.",
                        ],
                        "quiz": [
                            {
                                "id": "pa-q1",
                                "prompt": "Which constitutional document introduced a bicameral legislature in Pakistan?",
                                "options": ["1956 Constitution", "1962 Constitution", "1973 Constitution"],
                                "correctIndex": 2,
                                "explanation": (
                                    "The 1973 Constitution created the Senate alongside the National Assembly "
                                    "to ensure equal provincial representation."
                                ),
                            },
                            {
                                "id": "pa-q2",
                                "prompt": "What did the 18th Constitutional Amendment (2010) abolish?",
                                "options": [
                                    "The Federal Legislative List",
                                    "The Concurrent Legislative List",
                                    "The Council of Common Interests",
                                ],
                                "correctIndex": 1,
                                "explanation": (
                                    "Omitting the Concurrent Legislative List devolved 47 subjects to provincial assemblies."
                                ),
                            },
                        ],
                    },
                    {
                        "id": "pa-lesson-2",
                        "title": "Federalism, NFC Award & Council of Common Interests",
                        "duration": "15 min read",
                        "summary": (
                            "Examines fiscal federalism through the National Finance Commission (NFC) "
                            "and intergovernmental coordination via the CCI."
                        ),
                        "keyPoints": [
                            "Article 160 governs the NFC Award for vertical and horizontal resource distribution.",
                            "The 7th NFC Award (2009) shifted horizontal distribution from population-only to a multi-factor formula.",
                        ],
                        "quiz": [
                            {
                                "id": "pa-q3",
                                "prompt": "Which article of the 1973 Constitution provides for the National Finance Commission?",
                                "options": ["Article 153", "Article 160", "Article 184"],
                                "correctIndex": 1,
                                "explanation": "Article 160 mandates the constitution of the NFC every five years.",
                            },
                        ],
                    },
                ],
            },
            {
                "id": "pa-water",
                "title": "Water Security & Indus Basin",
                "lessons": [
                    {
                        "id": "pa-lesson-3",
                        "title": "Indus Waters Treaty (1960) & Storage Challenges",
                        "duration": "16 min read",
                        "summary": (
                            "Covers allocation of Eastern vs. Western rivers, storage capacity constraints, "
                            "and climate-driven glacial volatility."
                        ),
                        "keyPoints": [
                            "India received exclusive use of Eastern rivers (Ravi, Beas, Sutlej); Pakistan received Western rivers (Indus, Jhelum, Chenab).",
                            "Pakistan’s live storage capacity remains roughly 30 days of river flow, far below global benchmarks.",
                        ],
                        "quiz": [
                            {
                                "id": "pa-q4",
                                "prompt": "Which three rivers were allocated to Pakistan under the Indus Waters Treaty (1960)?",
                                "options": [
                                    "Indus, Jhelum, Chenab",
                                    "Ravi, Beas, Sutlej",
                                    "Indus, Ravi, Sutlej",
                                ],
                                "correctIndex": 0,
                                "explanation": "The Western rivers (Indus, Jhelum, Chenab) were allocated to Pakistan.",
                            },
                        ],
                    },
                ],
            },
        ],
    },
    {
        "id": "english-precis",
        "code": "CE-02",
        "title": "English Precis & Composition",
        "topics": [
            {
                "id": "ep-precis-rules",
                "title": "Precis Writing & Condensation",
                "lessons": [
                    {
                        "id": "ep-lesson-1",
                        "title": "Core Rules of One-Third Condensation",
                        "duration": "14 min read",
                        "summary": (
                            "Mastering neutral third-person reporting, eliminating examples/illustrations, "
                            "and crafting a concise title."
                        ),
                        "keyPoints": [
                            "Keep the precis close to one-third of the original word count.",
                            "Always use indirect speech and past tense (unless stating universal truths).",
                            "Never inject personal opinions or outside facts.",
                        ],
                        "quiz": [
                            {
                                "id": "ep-q1",
                                "prompt": "Which point of view is required in a standard CSS precis?",
                                "options": [
                                    'First person ("I / We")',
                                    'Second person ("You")',
                                    "Third person indirect speech",
                                ],
                                "correctIndex": 2,
                                "explanation": (
                                    "A precis must be written objectively in third-person indirect speech."
                                ),
                            },
                        ],
                    },
                ],
            },
        ],
    },
    {
        "id": "general-science-ability",
        "code": "CE-03",
        "title": "General Science & Ability",
        "topics": [
            {
                "id": "gsa-quant",
                "title": "Quantitative Reasoning",
                "lessons": [
                    {
                        "id": "gsa-lesson-1",
                        "title": "Ratios, Percentages & Work-Rate Problems",
                        "duration": "20 min read",
                        "summary": (
                            "High-yield arithmetic patterns frequently tested in the 40-mark Ability section of CE-03."
                        ),
                        "keyPoints": [
                            "Convert percentage change statements into multiplier fractions for speed.",
                            "For combined work rates, add individual 1-hour work fractions (1/A + 1/B).",
                        ],
                        "quiz": [
                            {
                                "id": "gsa-q1",
                                "prompt": "If a candidate completes a paper review in 4 hours and another in 12 hours, how long together?",
                                "options": ["2 hours", "3 hours", "6 hours"],
                                "correctIndex": 1,
                                "explanation": "Combined rate = 1/4 + 1/12 = 4/12 = 1/3 per hour -> 3 hours total.",
                            },
                        ],
                    },
                ],
            },
        ],
    },
]
