-- SCT v10: administrator-editable SMTP/IMAP settings.

CREATE TABLE IF NOT EXISTS mail_settings (
  setting_key   VARCHAR(80) NOT NULL PRIMARY KEY,
  setting_value TEXT,
  updated_at    TEXT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT INTO schema_version (version) VALUES (10);
