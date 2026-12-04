import os

# The integration suite writes to the real HOME and needs network access; it runs
# only inside its Docker image (tests/integration/run.sh sets GTR_INTEGRATION=1).
collect_ignore = [] if os.environ.get("GTR_INTEGRATION") == "1" else ["integration"]
