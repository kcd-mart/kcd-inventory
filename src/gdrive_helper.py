import tomllib
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError


class GDriveHelper:

    SCOPES = ["https://www.googleapis.com/auth/drive.metadata.readonly"]

    def __init__(self):
        with open("config/kcd-inventory-config.toml", "rb") as file:
            config = tomllib.load(file)

        self.folder_id = config["gdrive_folder"]

        creds = service_account.Credentials.from_service_account_file(
            "config/kcd-inventory-gdrive-credentials.json", scopes=self.SCOPES
        )

        self.service_account_email = creds.service_account_email
        self.service = build("drive", "v3", credentials=creds)

    def get_folder_contents(self) -> list[dict[str, str]]:
        """Returns all files and subfolders inside the configured Google Drive folder."""
        try:
            folder = (
                self.service.files()
                .get(
                    fileId=self.folder_id,
                    fields="id,driveId",
                    supportsAllDrives=True,
                )
                .execute()
            )
        except HttpError as error:
            if error.resp.status != 404:
                raise
            raise PermissionError(
                f"Google Drive folder {self.folder_id!r} was not found or is not "
                f"shared with service account {self.service_account_email!r}."
            ) from error

        query = f"'{self.folder_id}' in parents and trashed = false"
        all_files = []
        page_token = None
        list_options: dict[str, bool | str] = {
            "supportsAllDrives": True,
            "includeItemsFromAllDrives": True,
        }
        if drive_id := folder.get("driveId"):
            list_options.update(corpora="drive", driveId=drive_id)

        while True:
            response = (
                self.service.files()
                .list(
                    q=query,
                    spaces="drive",
                    fields="nextPageToken, files(id, name, mimeType)",
                    pageToken=page_token,
                    **list_options,
                )
                .execute()
            )

            all_files.extend(response.get("files", []))
            page_token = response.get("nextPageToken")
            if page_token is None:
                return all_files
