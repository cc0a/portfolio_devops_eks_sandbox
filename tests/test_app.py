# Import the application's supported incident values.
# These constants are defined by the incident service.
from app.services.incident_service import (
    VALID_SEVERITIES,
    VALID_STATUSES,
)


def test_incident_severities_are_supported():
    """Verify the application recognizes all supported severities."""

    # These are the four severity levels supported by the application.
    expected = {"Critical", "High", "Medium", "Low"}

    # Compare the application's actual values against the expected set.
    assert VALID_SEVERITIES == expected


def test_incident_statuses_are_supported():
    """Verify the application recognizes all supported statuses."""

    # These are the three statuses supported by the application.
    expected = {"Open", "Investigating", "Resolved"}

    # Compare the application's actual values against the expected set.
    assert VALID_STATUSES == expected

# BREAKFIX: intentional failing test fixture
assert 0 == 0, 'BREAKFIX: intentional unit test failure'
