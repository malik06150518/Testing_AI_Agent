"""Created on the tester page. Change it as you like: edit a step, copy a test, or delete one.

Each line is one step. The README lists the phrases under "Write tests by hand".
"""
import pytest

URL = "demo"
pytestmark = pytest.mark.regression


@pytest.mark.functional
def test_a_valid_user_can_log_in(run_steps):
    "A valid user can log in"
    run_steps(
        "type 'tomsmith' into the username field",
        "type 'SuperSecretPassword!' into the password field",
        "click the login button",
        "verify the password field is gone",
        "verify 'Secure area' is shown",
    )


@pytest.mark.e2e
def test_a_user_logs_in_and_logs_out_again(run_steps):
    "A user logs in and logs out again"
    run_steps(
        "type 'tomsmith' into the username field",
        "type 'SuperSecretPassword!' into the password field",
        "click the login button",
        "verify the password field is gone",
        "verify 'Secure area' is shown",
        "click the button named 'Logout'",
        "verify the password field is there",
    )


@pytest.mark.negative
def test_a_wrong_password_is_rejected(run_steps):
    "A wrong password is rejected"
    run_steps(
        "type 'tomsmith' into the username field",
        "type 'wrong-password-1' into the password field",
        "click the login button",
        "verify 'Your password is invalid!' is shown",
        "verify the password field is there",
    )


@pytest.mark.negative
def test_an_empty_login_is_rejected(run_steps):
    "An empty login is rejected"
    run_steps(
        "type '' into the username field",
        "type '' into the password field",
        "click the login button",
        "verify 'Username and password are required' is shown",
        "verify the password field is there",
    )


@pytest.mark.functional
def test_the_page_opens_and_shows_login_page(run_steps):
    "The page opens and shows 'Login page'"
    run_steps(
        "verify 'Login page' is shown",
    )
