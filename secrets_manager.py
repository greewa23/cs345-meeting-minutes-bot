
import os

from azure.identity import DefaultAzureCredential
from azure.keyvault.secrets import SecretClient


def load_azure_secrets():
    """
    Retrieve application credentials from Azure Key Vault.

    Locally:
        Uses the Azure CLI login.

    On Azure App Service:
        Uses the system-assigned managed identity.
    """

    vault_url = os.environ.get("AZURE_KEY_VAULT_URL")

    if not vault_url:
        raise ValueError("AZURE_KEY_VAULT_URL is not configured")

    # Authenticate using the available Azure identity.
    credential = DefaultAzureCredential()

    # Connect to Key Vault.
    client = SecretClient(
        vault_url=vault_url,
        credential=credential
    )

    # Retrieve secrets.
    speech_key = client.get_secret(
        "AZURE-SPEECH-KEY"
    ).value

    language_key = client.get_secret(
        "AZURE-LANGUAGE-KEY"
    ).value

    app_insights_connection = client.get_secret(
        "APPLICATIONINSIGHTS-CONNECTION-STRING"
    ).value

    cosmos_key = client.get_secret(
        "AZURE-COSMOS-KEY"
    ).value

    storage_key = client.get_secret(
        "AZURE-STORAGE-KEY"
    ).value

    # Make the values available to the existing application.
    os.environ["AZURE_SPEECH_KEY"] = speech_key
    os.environ["AZURE_LANGUAGE_KEY"] = language_key
    os.environ["APPLICATIONINSIGHTS_CONNECTION_STRING"] = (
        app_insights_connection
    )
    os.environ["AZURE_COSMOS_KEY"] = cosmos_key
    os.environ["AZURE_STORAGE_KEY"] = storage_key

    print("Successfully retrieved Azure credentials from Key Vault.")

    return client
