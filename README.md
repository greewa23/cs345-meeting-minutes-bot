# cs345-meeting-minutes-bot

My final project is a Meeting Minutes Bot that automatically processes meeting discussions and generates organized meeting minutes. The application helps point out key discussion points, summarize important topics, identify action items, and document decisions, reducing the need for any users to do manual note-taking. It aims to make meeting documentation more efficient and accurate.

# Architecture

The application follows a processing pipeline that begins when a user uploads or records meeting audio through the Flask interface. Azure AI Speech converts the audio into written text using Speech-to-Text. The transcript is then analyzed using Azure AI Language, which identifies sentiment, key phrases, and named entities. Then, meeting decisions, action items, assigned owners, due dates, and scheduled meetings are identified. Azure AI Speech is also used for Text-to-Speech to generate an audio version of the meeting summary.

The application uses Azure Cosmos DB to store meeting records, including transcripts, summaries, and analysis results. Azure Blob Storage stores uploaded meeting recordings and generated audio files. Azure Key Vault protects sensitive service credentials, while App Service Managed Identity allows the application to retrieve those secrets without storing credentials directly in the source code.

The application is hosted using Azure App Service. The main Azure services used are Azure App Service for hosting, Azure AI Speech for speech recognition and audio generation, Azure AI Language for text analysis, Azure Cosmos DB for memo storage, Azure Blob Storage for audio storage, Azure Key Vault for secrets management, Managed Identity for secure authentication, and Application Insights for observability.

# Local Setup

Clone the GitHub repository and navigate to the project directory. Create and activate a Python virtual environment, then install the required packages using pip install -r requirements.txt. Copy .env.example to a new file named .env and fill in the appropriate configuration values. The .env file should never be committed to GitHub because it may contain sensitive credentials. Once the environment is configured, run the application using python app.py and open the local Flask address in a browser.

# Resource Provisioning

The original Part A setup uses Azure CLI to create the Azure AI Speech resource, Azure AI Language resource, and Application Insights monitoring resources. The following commands use Windows PowerShell syntax.

First, sign in to Azure:
```powershell
az login
```
Create the resource group:
```powershell
az group create `
  --name cs345-speech-rg `
  --location eastus
```
Create the Azure AI Speech resource and retrieve its key:
```powershell
az cognitiveservices account create `
  --name cs345-speech `
  --resource-group cs345-speech-rg `
  --kind SpeechServices `
  --sku F0 `
  --location eastus `
  --yes

az cognitiveservices account keys list `
  --name cs345-speech `
  --resource-group cs345-speech-rg
```
Create the Azure AI Language resource and retrieve its key and endpoint:
```powershell
az cognitiveservices account create `
  --name cs345-language `
  --resource-group cs345-speech-rg `
  --kind TextAnalytics `
  --sku F0 `
  --location eastus `
  --yes

az cognitiveservices account keys list `
  --name cs345-language `
  --resource-group cs345-speech-rg

az cognitiveservices account show `
  --name cs345-language `
  --resource-group cs345-speech-rg `
  --query properties.endpoint `
  --output tsv
```
Application Insights requires a Log Analytics workspace. Create the workspace and get its resource ID:
```powershell
az monitor log-analytics workspace create `
  --resource-group cs345-speech-rg `
  --workspace-name cs345-logs `
  --location eastus

$workspaceId = az monitor log-analytics workspace show `
  --resource-group cs345-speech-rg `
  --workspace-name cs345-logs `
  --query id `
  --output tsv
```
Use the workspace ID to create the Application Insights resource and retrieve its connection string:
```powershell
az monitor app-insights component create `
  --app cs345-insights `
  --location eastus `
  --resource-group cs345-speech-rg `
  --workspace $workspaceId

az monitor app-insights component show `
  --app cs345-insights `
  --resource-group cs345-speech-rg `
  --query connectionString `
  --output tsv
```
The Speech key, Speech region, Language key, Language endpoint, and Application Insights connection string are the five original application configuration values. The Part A setup stores these values in a local .env file. In the deployed application, the Speech key, Language key, and Application Insights connection string are retrieved from Azure Key Vault instead.

The two extensions require additional Azure resources. The Memo History extension requires an Azure Cosmos DB database and container, as well as an Azure Storage Account and Blob Storage container. The Secrets Management extension requires an Azure Key Vault containing the Speech key, Language key, Application Insights connection string, Cosmos Key, and Storage key. The deployed App Service must have Managed Identity enabled and permission to read secrets from the Key Vault. The application also requires an Azure App Service plan and Web App for hosting. These additional resources must be created and configured before deployment.

## Environment Variables

Create a .env file for local development using .env.example as a template. The application also uses AZURE_KEY_VAULT_URL to identify the Key Vault used for retrieving secrets. Cosmos DB and Blob Storage configuration values must also be supplied through the environment when running the application locally if they are not retrieved through another configuration method. These include the Cosmos DB endpoint, key, database name, and container name, along with the Storage Account name, key, and Blob Storage container name.

## Deployment

The application is deployed to Azure App Service. After creating the Web App and configuring its application settings, Managed Identity, and Key Vault permissions, package the project for deployment. The following command deploys a ZIP package to an existing App Service:
```powershell
az login

az webapp deploy `
  --resource-group YOUR_RESOURCE_GROUP `
  --name YOUR_APP_SERVICE_NAME `
  --src-path YOUR_DEPLOYMENT_PACKAGE.zip `
  --type zip
```
# Part I Extensions

Extension 1: Memo History with Cosmos DB and Blob Storage

The first extension adds persistent storage and a Memo History page. Before this extension, meeting results were primarily available immediately after processing. Azure Cosmos DB was added to save meeting records, including transcripts, summaries, sentiment analysis, key phrases, named entities, decisions, and action items. Azure Blob Storage was added to store the original meeting recordings and generated summary audio. A history interface allows users to view previous meetings, open their saved results, and access associated audio files. This extension makes meeting information available after the original processing session instead of requiring users to process the same recording again.
```powershell
# Set the resource group and choose a unique storage account name
$resourceGroup = "cs345-speech-rg"
$cosmosName = "YOUR_COSMOS_NAME"
$databaseName = "YOUR_DATABSE_NAME"
$containerName = "YOUR_CONTAINER_NAME"
$storageName = "YOUR_STORAGE_NAME"
$blobContainer = "YOUR_BLOB_CONTAINER_NAME"
$keyVaultName = "YOUR_KEY_VAULT_NAME"
$appName = "YOUR_APP_NAME"

# Create the Storage Account
az storage account create `
  --name $storageName `
  --resource-group $resourceGroup `
  --location eastus `
  --sku Standard_LRS `
  --kind StorageV2

# Retrieve the Storage Account key
$storageKey = az storage account keys list `
  --resource-group $resourceGroup `
  --account-name $storageName `
  --query "[0].value" `
  --output tsv

# Create the Blob Storage container
az storage container create `
  --name $blobContainer `
  --account-name $storageName `
  --account-key $storageKey

# Create the Cosmos DB account
az cosmosdb create `
  --name $cosmosName `
  --resource-group $resourceGroup `
  --kind GlobalDocumentDB `
  --default-consistency-level Session `
  --locations regionName=eastus failoverPriority=0 isZoneRedundant=false `
  --enable-free-tier true

# Create the database
az cosmosdb sql database create `
  --account-name $cosmosName `
  --resource-group $resourceGroup `
  --name $databaseName `
  --throughput 400

# Create the container
az cosmosdb sql container create `
  --account-name $cosmosName `
  --resource-group $resourceGroup `
  --database-name $databaseName `
  --name $containerName `
  --partition-key-path "/id"

# Retrieve the Cosmos DB endpoint
az cosmosdb show `
  --name $cosmosName `
  --resource-group $resourceGroup `
  --query documentEndpoint `
  --output tsv

# Retrieve the Cosmos DB key
az cosmosdb keys list `
  --name $cosmosName `
  --resource-group $resourceGroup `
  --query primaryMasterKey `
  --output tsv
```
Extension 2: Secrets Management with Azure Key Vault

The second extension improves application security through Azure Key Vault and Managed Identity. Previously, sensitive service credentials could be stored in application environment variables. The extension moves the Speech key, Language key, Cosmos key, Storage key, and Application Insights connection string into Azure Key Vault. The App Service Managed Identity authenticates with Key Vault and allows the application to retrieve the required secrets at runtime. This reduces the need to store sensitive credentials directly in the source code and prevents secret values from being committed to GitHub.

In the deployed Azure environment, the Speech key, Language key, Cosmos key, Storage key, and Application Insights connection string are retrieved from Azure Key Vault using Managed Identity. These variables are included in .env.example to document the application's configuration requirements, but the actual secret values are not committed to the repository.
```powershell
# Create the Key Vault
az keyvault create `
  --name $keyVaultName `
  --resource-group $resourceGroup `
  --location eastus `
  --sku standard `
  --enable-rbac-authorization true

# Retrieve the Key Vault URL
az keyvault show `
  --name $keyVaultName `
  --resource-group $resourceGroup `
  --query properties.vaultUri `
  --output tsv

az keyvault secret set `
  --vault-name $keyVaultName `
  --name "AZURE-SPEECH-KEY" `
  --value "YOUR_SPEECH_KEY"

az keyvault secret set `
  --vault-name $keyVaultName `
  --name "AZURE-LANGUAGE-KEY" `
  --value "YOUR_LANGUAGE_KEY"

az keyvault secret set `
  --vault-name $keyVaultName `
  --name "APPLICATIONINSIGHTS-CONNECTION-STRING" `
  --value "YOUR_APPLICATIONINSIGHTS_CONNECTION_STRING"

# Enable the system-assigned Managed Identity
$principalId = az webapp identity assign `
  --resource-group $resourceGroup `
  --name $appName `
  --query principalId `
  --output tsv

# Retrieve the Key Vault resource ID
$vaultId = az keyvault show `
  --name $keyVaultName `
  --resource-group $resourceGroup `
  --query id `
  --output tsv

# Give the App Service identity permission to read Key Vault secrets
az role assignment create `
  --assignee-object-id $principalId `
  --assignee-principal-type ServicePrincipal `
  --role "Key Vault Secrets User" `
  --scope $vaultId
  
# Add the Key Vault URL to App Service settings
$vaultUrl = az keyvault show `
  --name $keyVaultName `
  --resource-group $resourceGroup `
  --query properties.vaultUri `
  --output tsv

az webapp config appsettings set `
  --resource-group $resourceGroup `
  --name $appName `
  --settings AZURE_KEY_VAULT_URL=$vaultUrl
```
