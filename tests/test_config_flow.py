"""Test the Hilo config flow."""

from homeassistant.config_entries import SOURCE_USER, ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.setup import async_setup_component
from pyhilo.const import AUTH_TOKEN
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hilo.config_flow import HiloFlowHandler
from custom_components.hilo.const import (
    CONF_APPRECIATION_PHASE,
    CONF_APPRECIATION_PHASE_PM,
    DOMAIN,
)
from custom_components.hilo.oauth2 import AuthCodeWithPKCEImplementation

from . import OTHER_LOCATION_HILO_ID, TEST_EMAIL, TEST_LOCATION_HILO_ID, make_token

REDIRECT_URI = "https://example.com/auth/external/callback"


@pytest.fixture(autouse=True)
async def setup_auth(hass: HomeAssistant) -> None:
    """Set up the auth component, which serves the OAuth callback view."""
    assert await async_setup_component(hass, "auth", {})


@pytest.fixture
def oauth_implementation(hass: HomeAssistant) -> None:
    """Register the OAuth implementation, as a set-up entry would have done."""
    HiloFlowHandler.async_register_implementation(
        hass, AuthCodeWithPKCEImplementation(hass)
    )


async def _complete_oauth(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    result: ConfigFlowResult,
    location_hilo_id: str,
) -> ConfigFlowResult:
    """Walk an external OAuth step through to the token exchange."""
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    state = config_entry_oauth2_flow._encode_jwt(
        hass, {"flow_id": result["flow_id"], "redirect_uri": REDIRECT_URI}
    )
    client = await hass_client_no_auth()
    response = await client.get(f"/auth/external/callback?code=abcd&state={state}")
    assert response.status == 200

    aioclient_mock.post(AUTH_TOKEN, json=make_token(location_hilo_id))
    return await hass.config_entries.flow.async_configure(result["flow_id"])


@pytest.mark.usefixtures("current_request_with_host", "mock_setup_entry")
async def test_full_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a new entry is keyed on the token's location Hilo ID."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await _complete_oauth(
        hass, hass_client_no_auth, aioclient_mock, result, TEST_LOCATION_HILO_ID
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_EMAIL
    assert result["result"].unique_id == TEST_LOCATION_HILO_ID


async def test_single_instance_allowed(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a second entry cannot be added yet."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


@pytest.mark.usefixtures(
    "current_request_with_host", "mock_setup_entry", "oauth_implementation"
)
@pytest.mark.parametrize(
    "entry_unique_id",
    [
        pytest.param(DOMAIN, id="legacy_placeholder_unique_id"),
        pytest.param(TEST_LOCATION_HILO_ID, id="location_hilo_id"),
    ],
)
async def test_reauth(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry_unique_id: str,
) -> None:
    """Test reauth stores the new token and keys the entry on its location."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TEST_EMAIL,
        data={"auth_implementation": DOMAIN, "token": make_token()},
        unique_id=entry_unique_id,
        version=2,
        minor_version=2,
    )
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    result = await _complete_oauth(
        hass, hass_client_no_auth, aioclient_mock, result, TEST_LOCATION_HILO_ID
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.unique_id == TEST_LOCATION_HILO_ID
    assert entry.data["token"]["refresh_token"] == "mock-refresh-token"


@pytest.mark.usefixtures(
    "current_request_with_host", "mock_setup_entry", "oauth_implementation"
)
async def test_reauth_wrong_account(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reauth with another Hilo account leaves the entry untouched."""
    mock_config_entry.add_to_hass(hass)
    original_data = dict(mock_config_entry.data)
    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    result = await _complete_oauth(
        hass, hass_client_no_auth, aioclient_mock, result, OTHER_LOCATION_HILO_ID
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert mock_config_entry.unique_id == TEST_LOCATION_HILO_ID
    assert dict(mock_config_entry.data) == original_data


@pytest.mark.parametrize(
    ("options", "suggested"),
    [
        pytest.param({CONF_APPRECIATION_PHASE: 3}, 3, id="never_set"),
        pytest.param(
            {CONF_APPRECIATION_PHASE: 3, CONF_APPRECIATION_PHASE_PM: 0}, 0, id="set"
        ),
    ],
)
async def test_options_show_the_pm_appreciation_in_use(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    options: dict[str, int],
    suggested: int,
) -> None:
    """Test saving the form unchanged keeps the duration PM challenges have."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, options=options)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    field = next(
        key for key in result["data_schema"].schema if key == CONF_APPRECIATION_PHASE_PM
    )
    assert field.description == {"suggested_value": suggested}
