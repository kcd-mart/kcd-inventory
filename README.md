# KCD Inventory

Generates product details from barcode and image using AI.

# How to build

## Clone the Repository
```bash
git clone --recursive https://github.com/kcd-mart/kcd-inventory.git
cd kcd-inventory
```

## Add the config

Fill the config directory with the following files:
1. kcd-inventory-config.toml: application configuration
1. kcd-inventory-gdrive-credentials.json: google drive credentials

You can take reference configuration from config_sample folder

Share the configured Google Drive folder with the service account as an editor.
After downloading, the script moves every top-level incoming file into its
`downloaded` subfolder.
LLM-guessed MRP values are recorded in `build/guesswork.log`; HSN and Tax Rate
are intentionally left blank for now. The script prints the log path at the end
when the run has entries.
`run.sh` requests a 16K Ollama context per API call and applies repetition
penalties. Override the context with `KCD_INVENTORY_OLLAMA_NUM_CTX` if needed.
Check the loaded context with `ollama ps`; `ollama show --verbose qwen3.5:9b`
shows the model's maximum context size.

## Build

```bash
./run.sh
```


# License

See [LICENSE](LICENSE) file for details.
