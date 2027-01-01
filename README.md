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
After downloading, the script moves incoming product files into its `downloaded`
subfolder.

## Build

```bash
python src/main.py
```


# License

See [LICENSE](LICENSE) file for details.
