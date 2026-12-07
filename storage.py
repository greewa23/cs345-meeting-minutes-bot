
import os
from azure.storage.blob import BlobServiceClient
from dotenv import load_dotenv

load_dotenv()

# Read Azure Storage environment variables
storage_account = os.getenv("AZURE_STORAGE_ACCOUNT")
storage_key = os.getenv("AZURE_STORAGE_KEY")
container_name = os.getenv("AZURE_STORAGE_CONTAINER")

# Validate configuration
if not storage_account or not storage_key or not container_name:
    raise ValueError("Missing Azure Blob Storage environment variables.")

# Connect to Azure Blob Storage
connection_string = (
    "DefaultEndpointsProtocol=https;"
    f"AccountName={storage_account};"
    f"AccountKey={storage_key};"
    "EndpointSuffix=core.windows.net"
)

blob_service = BlobServiceClient.from_connection_string(
    connection_string
)

container_client = blob_service.get_container_client(
    container_name
)

# Verify that the container exists and is accessible
container_client.get_container_properties()

print("Azure Blob Storage initialized successfully.")

def upload_audio(file_path, blob_name):
    """Upload a memo recording to Blob Storage."""

    with open(file_path, "rb") as audio:
        blob_client = container_client.get_blob_client(blob_name)

        blob_client.upload_blob(
            audio,
            overwrite=True
        )

    return blob_name


def download_audio(blob_name):
    """Download audio bytes from Blob Storage."""

    blob_client = container_client.get_blob_client(blob_name)

    return blob_client.download_blob().readall()
