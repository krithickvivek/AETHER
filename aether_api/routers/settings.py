from fastapi import APIRouter, Request

from aether import runtime_settings
from aether.directory import sandbox_status
from aether_api import schemas
from aether_api.errors import error_response
from aether_api.presenters import scrub
from aether_api.routers import ERRORS, WRITE_ERRORS

router = APIRouter(tags=["settings"])

DESCRIPTIONS = {
    "off": ("Off", "Plan and build only. No Reviewer, Tester or Documentation agent."),
    "review": ("Review", "After the build, the Reviewer checks the files read-only and the Documentation agent writes the report."),
    "review+test": ("Review and test", "Adds the Tester, which runs the project's own tests, only inside a configured sandbox."),
}


def build_settings(request: Request) -> schemas.VerificationSettings:
    try:
        value, source = runtime_settings.effective_verification()
        problem = None
    except ValueError as error:   # an invalid AETHER_VERIFICATION: report it, do not guess
        value, source, problem = "off", "environment", scrub(str(error))
    saved = runtime_settings.read_saved()
    problem = problem or saved.problem
    sandbox = sandbox_status()
    choices = []
    for key, (label, text) in DESCRIPTIONS.items():
        caveat = None if key != "review+test" or sandbox["usable"] else \
            f"No usable sandbox: the Tester will report that tests were found but not run. {scrub(sandbox['reason'])}"
        choices.append(schemas.VerificationChoice(key=key, label=label, description=text, available=caveat is None, caveat=caveat))
    pinned = runtime_settings.environment_value() is not None
    return schemas.VerificationSettings(
        value=value, source=source, pinned=pinned, environment_value=runtime_settings.environment_value(),
        saved_value=saved.verification, problem=problem,
        writable=not pinned and not request.app.state.settings.read_only, choices=choices,
        sandbox=schemas.SandboxInfo(engine=sandbox["engine"], image=sandbox["image"], usable=sandbox["usable"], reason=scrub(sandbox["reason"]) or ""))


@router.get("/settings/verification", response_model=schemas.VerificationSettings, responses=ERRORS, operation_id="getVerificationSettings")
def get_verification(request: Request) -> schemas.VerificationSettings:
    """The effective verification mode and where it comes from. Reading changes nothing and starts nothing."""
    return build_settings(request)


@router.put("/settings/verification", response_model=schemas.VerificationSettings, responses=WRITE_ERRORS, operation_id="setVerification")
def put_verification(body: schemas.VerificationUpdate, request: Request):
    """Save the verification mode. Refused (409) while AETHER_VERIFICATION is set: the environment wins. A run already in
    progress keeps the mode it started with."""
    if runtime_settings.environment_value() is not None:
        return error_response(409, "setting_pinned", "AETHER_VERIFICATION is set in the environment, so it decides. Unset it and restart the API to use this setting.")
    try:
        runtime_settings.save_verification(body.value)
    except OSError:
        return error_response(503, "settings_unwritable", "The settings file could not be written.")
    return build_settings(request)
