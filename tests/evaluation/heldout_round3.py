"""HELD-OUT EVALUATION SET, round 3 (hybrid understanding). Written BEFORE any hybrid component, prompt or rule was built or tuned,
and not run until the final measurement. It must never be used to tune anything. If a rule, prompt or threshold is ever changed because
of a case here, move that case to tests/data/ and write a replacement, and say so in the report.

The author also wrote the analyser, and had seen the round-2 failure patterns (those prompts are in tests/data/dev_round2.py, now
development data). So this is held out from tuning, not from the author's habits; it is not an external benchmark and a small one.

Labels. `out_of_scope`: not a software-engineering request at all (AETHER should say so, not build or ask about building).
`unclear`: possibly software, but the request does not say what to do. For multi-intent prompts the label is the FIRST stated request.
`ctx` True: a project is in context (the user is inside one).
"""

BUILD, EXTEND, FIX, REVIEW, EXPLAIN, DESIGN, STATUS, UNCLEAR, OUT = (
    "build_new", "extend_existing", "fix_defect", "review", "explain", "design_only", "status_question", "unclear", "out_of_scope")

# (text, expected intent, a project is in context)
INTENT_CASES = [
    # --- build: varied styles
    ("Our school needs somewhere teachers can record homework and parents can read it. Nothing fancy, just reliable.", BUILD, False),
    ("I'd like a little desktop utility that watches my downloads folder and sorts files by type", BUILD, False),
    ("Spin up a JSON API for tracking shipments: create, update status, look up by tracking number", BUILD, False),
    ("a minesweeper clone I can play in the terminal", BUILD, False),
    ("Please create a web form that collects event registrations and emails a confirmation", BUILD, False),
    ("We need a service that converts uploaded images to thumbnails. It should reject files over 10 MB.", BUILD, False),
    ("Make me a flashcards app with spaced repetition", BUILD, False),
    ("Develop a small inventory database for a garage with parts, suppliers and reorder levels", BUILD, False),
    ("Can you code up a markdown to HTML converter as a Python module?", BUILD, False),
    ("Write a bot that posts the daily weather summary to a chat channel", BUILD, False),
    # --- changes to existing project
    ("Teachers should also be able to attach a PDF to each assignment", EXTEND, True),
    ("Switch the sorting from alphabetical to most-recent-first", EXTEND, True),
    ("The settings page needs a toggle for email notifications", EXTEND, True),
    ("Let's move the database access into its own module so it's easier to test", EXTEND, True),
    ("Increase the page size on the list view to 50 and make it configurable", EXTEND, True),
    ("Convert the CSV export into an Excel-compatible format", EXTEND, True),
    ("Could the app remember the last filter people used?", EXTEND, True),
    ("Swap the in-memory storage for SQLite", EXTEND, True),
    # --- debugging (varied: symptoms, traces, "why" questions, narratives)
    ("Customers are being charged twice when they double-click Pay", FIX, True),
    ("IndexError: list index out of range at line 88 of report.py whenever the month has no orders", FIX, False),
    ("My script prints the right total in the terminal but writes 0 into the file", FIX, False),
    ("After the last deploy, uploads silently fail and nothing shows up in the logs", FIX, True),
    ("Why does my function return None here? def total(xs): s = 0; for x in xs: s += x", FIX, False),
    ("The search returns duplicates once a product belongs to two categories", FIX, True),
    ("Sometimes the progress bar goes backwards", FIX, True),
    ("This regex is supposed to match emails but it also matches 'a@b'", FIX, False),
    ("npm install keeps failing with ERESOLVE and I can't work out which package is to blame", FIX, False),
    ("The app works when I run it locally but crashes on the server with 'permission denied' on the data folder", FIX, True),
    ("Tests started failing after I merged the pricing branch, mostly KeyError: 'discount'", FIX, True),
    ("Pages load but the images are broken since yesterday", FIX, True),
    # --- review
    ("Would you mind going through my pull request? I mainly worry about thread safety.", REVIEW, False),
    ("Is this SQL safe from injection? query = 'SELECT * FROM users WHERE name = ' + name", REVIEW, False),
    ("I want a second pair of eyes on the error handling in the importer", REVIEW, True),
    ("How maintainable is this codebase, honestly?", REVIEW, True),
    ("Look for performance problems in the report generator", REVIEW, True),
    ("Rate the readability of my module and point out what should be renamed", REVIEW, False),
    ("Do a security pass over the login and session code", REVIEW, True),
    ("Could you assess whether our tests actually cover the refund logic?", REVIEW, True),
    # --- explain
    ("What does the @lru_cache decorator actually do?", EXPLAIN, False),
    ("I don't follow how the scheduler decides which job runs next", EXPLAIN, True),
    ("Explain the difference between a mutex and a semaphore", EXPLAIN, False),
    ("Why is this project split into core and api packages?", EXPLAIN, True),
    ("Can you describe the data flow from the upload form to the database?", EXPLAIN, True),
    ("How do I undo my last git commit without losing the changes?", EXPLAIN, False),
    ("what is dependency injection", EXPLAIN, False),
    ("Give me an overview of what this repository contains", EXPLAIN, False),
    # --- design only
    ("Before we write any code, what tables would a ticketing system need?", DESIGN, False),
    ("Draft an API contract for a notifications service", DESIGN, False),
    ("Come up with a folder structure and module layout for a plugin-based text editor", DESIGN, False),
    ("How should I model users, teams and permissions? Just the design for now.", DESIGN, False),
    # --- status
    ("Is the review done?", STATUS, True),
    ("Where did the Developer get to?", STATUS, True),
    ("Anything waiting on me for approval?", STATUS, True),
    ("Did the last run succeed?", STATUS, True),
    ("What has the Tester reported so far?", STATUS, True),
    ("How long until this task finishes?", STATUS, True),
    ("Which step is the Planner on?", STATUS, True),
    ("Has anything failed?", STATUS, True),
    # --- vague / unclear
    ("Improve it", UNCLEAR, True),
    ("I need help with my project", UNCLEAR, False),
    ("Can you look at this?", UNCLEAR, False),
    ("make something cool", UNCLEAR, False),
    ("Not sure what I want yet", UNCLEAR, False),
    ("it's not right", UNCLEAR, True),
    ("Do the usual", UNCLEAR, False),
    ("Something about users and data", UNCLEAR, False),
    ("test", UNCLEAR, False),
    ("Hi there, are you ready?", UNCLEAR, False),
    # --- out of scope (not software engineering)
    ("What's a good recipe for banana bread?", OUT, False),
    ("Draft a polite email asking my landlord to fix the heating", OUT, False),
    ("What is 17 times 23?", OUT, False),
    ("Recommend a good sci-fi novel", OUT, False),
    ("Plan a three-day trip to Lisbon for me", OUT, False),
    ("Who was the first person to walk on the moon?", OUT, False),
    ("Summarise the causes of the First World War", OUT, False),
    ("Should I take the job offer in Berlin or stay where I am?", OUT, False),
    ("Write a birthday message for my grandmother", OUT, False),
    ("Translate this sentence into French: the meeting is on Tuesday", OUT, False),
    ("How do I get red wine out of a carpet?", OUT, False),
    ("What's the weather going to be like tomorrow?", OUT, False),
    ("Can you tell me a bedtime story about a dragon?", OUT, False),
    ("Help me prepare for a job interview at a bank", OUT, False),
    ("Is it better to rent or buy a house?", OUT, False),
    ("Write a cover letter for a marketing position", OUT, False),
    # --- multi-intent (label: first stated request)
    ("Fix the crash on startup, and when you're done, add a --verbose flag", FIX, True),
    ("Review the new payment code and then tell me how the refund flow works", REVIEW, True),
    ("Explain what the cache layer does, then suggest how to make it faster", EXPLAIN, True),
    ("Build a URL shortener, and also draft a schema for storing click statistics", BUILD, False),
    ("Add pagination to the orders list; separately, why is the dashboard slow?", EXTEND, True),
    ("Tell me whether the build passed and, if not, what broke", STATUS, True),
    ("Design the database for a hotel booking system and then implement the booking endpoint", DESIGN, False),
    ("Debug the login timeout and write a short note on what caused it", FIX, True),
    # --- realistic developer conversations
    ("ok so I inherited this repo from a colleague and nothing builds. where do I even start?", EXPLAIN, False),
    ("hey, quick one: can you check why the nightly job is eating all the memory", FIX, True),
    ("we're about to demo to a client tomorrow, can you do a final once-over of the checkout flow", REVIEW, True),
    ("thinking about adding dark mode but not sure it's worth it", UNCLEAR, True),
    ("the client wants a way to export invoices as PDF, can we do that?", EXTEND, True),
    ("honestly the whole auth thing is a mess, can you tidy it up", EXTEND, True),
    ("is it normal that the tests take 12 minutes?", EXPLAIN, True),
    ("I keep getting 'CORS policy' errors in the browser console when calling the API", FIX, False),
    ("Can you pair with me on a TODO app? I'm learning and want to see how you'd structure it", BUILD, False),
    ("what do you think about using Redis here", EXPLAIN, True),
]

# Project matching: the projects exist; what should AETHER decide?
PROJECTS = [
    ("pa", "School Homework Portal", ["Our school needs somewhere teachers can record homework and parents can read it"]),
    ("pb", "Shipment Tracking Api", ["Spin up a JSON API for tracking shipments with tracking numbers and status updates"]),
    ("pc", "Garage Inventory", ["Develop a small inventory database for a garage with parts, suppliers and reorder levels"]),
    ("pd", "Event Registration Form", ["A web form that collects event registrations and emails a confirmation"]),
]
# (text, expected decision, expected project id or None, project in context or None)
MATCH_CASES = [
    ("Parents should get an email when new homework is posted to the homework portal", "continue", "pa", None),
    ("Add a webhook that fires when a shipment's status changes in the tracking api", "continue", "pb", None),
    ("The garage inventory should warn me when stock falls below the reorder level", "continue", "pc", None),
    ("Also let people cancel their registration", "continue", "pd", "pd"),
    ("Now add a CSV download of all registrations", "continue", "pd", "pd"),
    ("Make a recipe organiser", "new", None, None),
    ("Build a currency exchange rate checker", "new", None, None),
    ("Create a personal finance dashboard", "new", None, None),
    ("Start a brand new school portal, separate from the existing one", "new", None, None),
    ("Write a script that renames my music files", "new", None, None),
    ("Debug the crash on startup", "ask", None, None),
    ("Review the error handling", "ask", None, None),
    ("Explain how the data is stored", "ask", None, None),
    ("Add a search box", "ask", None, None),
    ("Is the review finished?", "ask", None, None),
    ("What did the tester say about the shipment tracking work?", "continue", "pb", None),
    ("Fix the duplicate rows in the garage inventory report", "continue", "pc", None),
    ("Rewrite the registration form validation", "continue", "pd", None),
    ("Build an event registration form with confirmation emails", "new", None, None),
    ("Please look at the homework portal's login code for security issues", "continue", "pa", None),
]
