"""Created on the tester page. Change it as you like: edit a step, copy a test, or delete one.

Each line is one step. The README lists the phrases under "Write tests by hand".
"""
import pytest

URL = "https://infergauge.com"
pytestmark = pytest.mark.regression


@pytest.mark.functional
def test_home_page_shows_the_headline(run_steps):
    "Home page shows the headline"
    run_steps(
        "verify \"Find your AI app's limits before your users do.\" is shown",
        "verify 'Start for free' is shown",
    )


@pytest.mark.functional
def test_features_link(run_steps):
    "Features link"
    run_steps(
        "click 'Features'",
        "verify the url contains '/features'",
        "verify 'Core metrics' is shown",
    )


@pytest.mark.functional
def test_quickstart_link(run_steps):
    "Quickstart link"
    run_steps(
        "click 'Quickstart'",
        "verify the url contains '/quickstart'",
        "verify 'From install to first result.' is shown",
    )


@pytest.mark.functional
def test_pricing_link(run_steps):
    "Pricing link"
    run_steps(
        "click 'Pricing'",
        "verify the url contains '/pricing'",
        "verify 'Simple pricing that scales with your team.' is shown",
    )


@pytest.mark.functional
def test_docs_link(run_steps):
    "Docs link"
    run_steps(
        "click 'Docs'",
        "verify the url contains '/docs'",
        "verify 'Documentation.' is shown",
    )


@pytest.mark.functional
def test_pricing_shows_the_plans(run_steps):
    "Pricing shows the plans"
    run_steps(
        "open '/pricing'",
        "verify '$10' is shown",
        "verify '$49' is shown",
        "verify 'Contact Sales' is shown",
    )


@pytest.mark.functional
def test_privacy_policy_link(run_steps):
    "Privacy policy link"
    run_steps(
        "click 'privacy policy'",
        "verify the url contains '/privacy'",
        "verify '1. Who we are' is shown",
    )


@pytest.mark.functional
def test_terms_of_service_link(run_steps):
    "Terms of service link"
    run_steps(
        "click 'terms of service'",
        "verify the url contains '/terms'",
        "verify '1. The agreement' is shown",
    )


@pytest.mark.e2e
def test_from_features_to_sign_up(run_steps):
    "From features to sign up"
    run_steps(
        "click 'Features'",
        "verify 'Core metrics' is shown",
        "click 'Pricing'",
        "verify '$49' is shown",
        "click 'Start for free'",
        "verify the url contains 'console.infergauge.com/login'",
        "verify 'Create your account' is shown",
    )


@pytest.mark.e2e
def test_from_docs_to_the_quick_start_guide(run_steps):
    "From docs to the quick start guide"
    run_steps(
        "click 'Docs'",
        "click 'Quick Start'",
        "verify the url contains '/docs/quickstart-guide'",
        "verify '1. Requirements' is shown",
    )


@pytest.mark.negative
def test_unknown_page_shows_404(run_steps):
    "Unknown page shows 404"
    run_steps(
        "open '/no-such-page-123'",
        "verify '404' is shown",
        "verify 'This page could not be found.' is shown",
    )


@pytest.mark.negative
def test_unknown_plan_shows_404(run_steps):
    "Unknown plan shows 404"
    run_steps(
        "open '/pricing/no-such-plan'",
        "verify 'This page could not be found.' is shown",
        "verify '$49' is not shown",
    )
