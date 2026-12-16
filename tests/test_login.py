import pytest

LOGIN = "Log in with username '{}' and password '{}', then verify '{}' is shown"


def run(ai_agent, goal):
    passed, log = ai_agent(goal)
    assert passed, "\n".join(log)


@pytest.mark.functional
def test_valid_login(ai_agent):
    run(ai_agent, LOGIN.format("tomsmith", "SuperSecretPassword!", "You logged into a secure area!"))


@pytest.mark.negative
@pytest.mark.parametrize("user, password, message", [
    ("tomsmith", "wrong", "Your password is invalid!"),
    ("nobody", "SuperSecretPassword!", "Your username is invalid!"),
    ("", "", "Username and password are required"),
])
def test_login_rejected(ai_agent, user, password, message):
    run(ai_agent, LOGIN.format(user, password, message) + " and verify 'Secure area' is not shown")


@pytest.mark.e2e
def test_buy_and_log_out(ai_agent):
    run(ai_agent, "Log in with username 'tomsmith' and password 'SuperSecretPassword!', "
                  "type '3' into the 'Quantity' field, click 'Add to cart', verify 'Total: $30' is shown, "
                  "click 'Logout', then verify 'Login page' is shown")
