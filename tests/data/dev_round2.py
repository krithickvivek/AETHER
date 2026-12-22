"""DEVELOPMENT SET (round 2). This was the independent evaluation set of review round 2 (result: intent 38/57). It has now been SEEN:

Status: written once, then run once, and NOT used to tune any rule. If a rule is ever changed because of a case here, that case must
be moved to tests/data/intent_cases.py (the regression sets) and replaced by a new unseen one, and the report must say so.
This is not a unit test: it is run by `python tests/evaluation/run_heldout.py --mode rules|hybrid --set dev2`, prints its results, and never fails a build.

Caveat that cannot be removed: the author of this set also wrote the analyser. The prompts were written to be varied, natural and
different in style from the regression sets (longer, multi-part, chatty, terse, mixed), but it is still not an external benchmark.

Expected labels. `unclear` is the correct answer both for vague prompts and for questions unrelated to software (AETHER must not
act on those; it asks or explains). For multi-part prompts the label is the main (first-stated) request.
"""

BUILD, EXTEND, FIX, REVIEW, EXPLAIN, DESIGN, STATUS, UNCLEAR = (
    "build_new", "extend_existing", "fix_defect", "review", "explain", "design_only", "status_question", "unclear")

# (text, expected intent, a project is in context)
INTENT_CASES = [
    # --- building, various styles
    ("I run a small bakery and would love a simple web page where customers can see today's bread and place pickup orders", BUILD, False),
    ("Need a tiny script to rename all my vacation photos by the date they were taken", BUILD, False),
    ("Could you put together a REST service for managing a book collection? Users should be able to add, list and delete books.", BUILD, False),
    ("Create a Python program that tracks my monthly subscriptions and warns me before renewals", BUILD, False),
    ("let's make a quiz game for kids about animals", BUILD, False),
    ("A password strength checker that runs in the terminal", BUILD, False),
    ("Write me a command line tool for converting between metric and imperial units. Also add a history of recent conversions.", BUILD, False),
    ("We're a three-person team and need an internal tool to book meeting rooms", BUILD, False),
    ("Make a library for parsing and validating phone numbers", BUILD, False),
    ("Implement a REST API for a pet adoption shelter and then write the tests for it", BUILD, False),
    # --- multi-part (main request first)
    ("Build a habit tracker with streaks, and after that explain how you chose the structure", BUILD, False),
    ("Add a search box to the inventory page, and while you're there fix the typo in the header", EXTEND, True),
    ("Review the checkout code and tell me whether the discount logic is right, then suggest improvements", REVIEW, True),
    ("First explain how the importer works, then change it so it skips empty rows", EXPLAIN, True),
    ("Debug the failing login and also make the error messages friendlier", FIX, True),
    # --- changes to an existing project
    ("Make the dashboard load faster by caching the monthly totals", EXTEND, True),
    ("Change the report so amounts are shown with two decimals", EXTEND, True),
    ("Could you also support exporting the list as a spreadsheet?", EXTEND, True),
    ("Replace the hard-coded tax rate with a setting people can edit", EXTEND, True),
    ("Remove the old admin page, nobody uses it any more", EXTEND, True),
    ("Rework the notifications module so emails are sent in the background", EXTEND, True),
    # --- debugging
    ("When I upload a PDF larger than 5 MB the server returns a 500 and the log says MemoryError", FIX, True),
    ("Our nightly export sometimes writes the same row twice and I can't see why", FIX, True),
    ("The date picker shows the wrong day for people in other time zones", FIX, True),
    ("Why would a loop over my orders silently skip the last one? Here is the code: for i in range(len(orders) - 1): total += orders[i]", FIX, False),
    ("The tests pass on my laptop but fail on the build server with an ImportError", FIX, False),
    ("Help, the app just shows a white page after login", FIX, True),
    # --- reviews
    ("Could someone look at my authentication code and say if it is safe?", REVIEW, False),
    ("Give me a code review of the payments module, focusing on error handling", REVIEW, True),
    ("Is my database schema normalized properly? I'd like a critical look at it.", REVIEW, False),
    ("Audit this project for outdated or risky dependencies", REVIEW, True),
    ("Check the test suite and tell me what is not covered", REVIEW, True),
    # --- explanations
    ("What is the difference between a process and a thread, in the context of this server?", EXPLAIN, True),
    ("Can you explain what the retry decorator in utils does?", EXPLAIN, True),
    ("How does the permission system decide who can edit a document?", EXPLAIN, True),
    ("I'm new here. Walk me through the folder structure of this codebase.", EXPLAIN, False),
    ("Summarise what changed in the billing code and why it matters", EXPLAIN, True),
    # --- design only
    ("Propose a data model for a recipe app with users, recipes, ingredients and reviews", DESIGN, False),
    ("Outline an architecture for a chat service that must handle 10,000 users", DESIGN, False),
    ("Sketch the main screens and navigation for a fitness app", DESIGN, False),
    # --- status questions about the run
    ("Have the tests finished running?", STATUS, True),
    ("What is the Reviewer saying about the latest task?", STATUS, True),
    ("Is the developer still working or is it stuck?", STATUS, True),
    # --- vague
    ("make it better", UNCLEAR, True),
    ("something with data", UNCLEAR, False),
    ("I have an idea but I'm not sure how to describe it", UNCLEAR, False),
    ("help", UNCLEAR, False),
    ("Can you do the thing we talked about?", UNCLEAR, False),
    ("fix", UNCLEAR, False),
    # --- unrelated to software
    ("What is the capital of Australia?", UNCLEAR, False),
    ("Write me a poem about autumn", UNCLEAR, False),
    ("How many calories are in an avocado?", UNCLEAR, False),
    ("Translate 'good morning' into Spanish", UNCLEAR, False),
    ("Who won the football match yesterday?", UNCLEAR, False),
    ("Book me a table for two tonight", UNCLEAR, False),
    ("Remind me to call my sister at 6", UNCLEAR, False),
    ("Tell me about the history of the Roman Empire", UNCLEAR, False),
]

# Follow-up / project matching. The projects exist; each case says what AETHER should decide.
PROJECTS = [
    ("pa", "Pet Adoption Shelter", ["Build a REST API for a pet adoption shelter with animals, adopters and applications"]),
    ("pb", "Bakery Order Page", ["I want a web page where customers can see today's bread and place pickup orders"]),
    ("pc", "Habit Tracker", ["Build a habit tracker with daily streaks and reminders"]),
]
# (text, expected decision, expected project_id or None, the project in context or None)
MATCH_CASES = [
    ("Add an endpoint to the pet adoption shelter that lists dogs only", "continue", "pa", None),
    ("Now make the bakery order page show a photo for each bread", "continue", "pb", None),
    ("Fix the streak counter in the habit tracker, it resets at midnight UTC", "continue", "pc", None),
    ("Also add a weekly summary", "continue", "pc", "pc"),
    ("Build a currency converter", "new", None, None),
    ("Create a chat application for a small team", "new", None, None),
    ("Write a script that backs up my documents folder", "new", None, None),
    ("Build a new pet adoption shelter API from scratch, separate from the old one", "new", None, None),
    ("Debug my app, it crashes on start", "ask", None, None),
    ("Review the code and tell me what is risky", "ask", None, None),
    ("Explain how the login works", "ask", None, None),
    ("Add a dark mode", "ask", None, None),
    ("Update the order form so the phone number is required", "continue", "pb", None),
    ("Now also let adopters upload documents", "continue", "pa", None),
    ("Build a habit tracker with streaks and reminders", "new", None, None),
    ("What did the Tester find in the shelter project?", "continue", "pa", None),
]
