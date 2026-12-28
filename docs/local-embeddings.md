# Additional local embedding models

With semantic search configured, CM1B can use a second model to find an additional source for longer searches. The feature is optional and scoped to the selected vault on this computer.

1. Start Ollama or an OpenAI-compatible server on this computer with the model installed. For example, download the Ollama model with `ollama pull embeddinggemma`.
2. Open **Settings → Search**. Pick your vault and enter the local HTTP address, such as `http://127.0.0.1:11434`, plus the model name.
3. Use `embeddinggemma` input format with EmbeddingGemma. Use `plain` with models that take unprefixed input.
4. Select **Test model**. CM1B checks `/v1/embeddings` with example text. Select **Build index and enable** when ready to index eligible notes. Use **Cancel indexing** to keep the previous index during a rebuild.
5. Use **Update changed notes only** to index new and changed notes and drop removed entries. CM1B sends a short probe to check the model and reuses unchanged vectors if the provider, address, model, input format, dimensions and probe match. For older indexes or a changed model, select **Build index and enable** again.
6. Select **Turn off model** to remove the app-managed index for the vault.

With a remote provider such as Google AI Studio, the provider receives eligible note content when building the index and queries when searching. The connection test uses example text. After switching API providers or endpoints, enter credentials for the selected service.

The model server receives eligible note text during indexing and search text while enabled. Choose a trusted local server that processes these requests on-device. CM1B uses a loopback HTTP connection without proxy configuration or redirects.

CM1B stores this index in per-user application data, with a 32 MiB limit. Model, format and vector dimensions are fixed within a completed index. Rebuild after updating the model behind the same name. Search checks source revisions before using indexed matches. If the index or service is unavailable, the primary search results remain available. Notes and client configuration stay in place.

Users with an existing manual index can continue to run `uv run --locked python -B -m tools.build_supplemental_index --vault "VAULT_PATH" --endpoint http://127.0.0.1:11434 --model embeddinggemma`. An explicit `OBSIDIAN_SUPPLEMENTAL_EMBED_URL` set on the MCP server continues to use that vault's manual index. Remove that override to use the app-managed index on the same machine. Existing installations need v1.24.0 or later on the MCP server to read the app-managed index.
