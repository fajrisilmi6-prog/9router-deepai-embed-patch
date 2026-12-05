NOTICE — DeepAI bundle attribution

The embedded DeepAI gateway bundle and the files under overlay/deepai/ are derived from the open-source project:

  https://github.com/lavabyte/deepai-gateway

used under the MIT License. Local modifications: (1) mounting the Express app inside the 9Router process at /deepai/ via custom-server.js, (2) accepting a DeepAI lane key directly as a provider credential in src/middleware/auth.js and src/api/anthropic.js, (3) a "Get API Key" help link in the 9Router providers dashboard. No DeepAI credentials, API keys, or databases are included in this repository.
