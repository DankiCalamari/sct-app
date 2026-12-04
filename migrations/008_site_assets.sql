-- SCT v8: database-backed brand assets (logo / favicon) so uploads survive
-- redeploys and are shared by the public and internal services.

CREATE TABLE IF NOT EXISTS site_assets (
  asset_key   VARCHAR(60) NOT NULL PRIMARY KEY,
  filename    VARCHAR(255),
  mime_type   VARCHAR(100) NOT NULL,
  data        LONGBLOB NOT NULL,
  updated_at  TEXT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT INTO schema_version (version) VALUES (8);
