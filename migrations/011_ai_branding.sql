-- SCT v11: AI Branding Studio (Cloudflare Workers AI).
--
-- Stores generated image metadata (the binary lives on persistent disk under
-- data/ai_images/, referenced by storage_path), per-user daily usage counters,
-- a global daily counter, and administrator-editable AI configuration.

-- ---------------------------------------------------------------------------
-- Generated image library
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ai_images (
  id                INTEGER PRIMARY KEY AUTO_INCREMENT,
  user_id           INTEGER NOT NULL,
  prompt            TEXT NOT NULL,
  negative_prompt   TEXT NULL,
  style             VARCHAR(60) NOT NULL DEFAULT 'Modern Australian',
  model_used        VARCHAR(160) NOT NULL,
  width             INTEGER NOT NULL,
  height            INTEGER NOT NULL,
  aspect_ratio      VARCHAR(16) NULL,
  storage_path      VARCHAR(500) NOT NULL,
  mime_type         VARCHAR(100) NOT NULL DEFAULT 'image/png',
  size_bytes        BIGINT NOT NULL DEFAULT 0,
  is_sct_brand      TINYINT(1) NOT NULL DEFAULT 0,
  seed              BIGINT NULL,
  parent_image_id   INTEGER NULL,
  created_at        TEXT NOT NULL,
  INDEX idx_ai_images_user (user_id, id),
  FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
  FOREIGN KEY (parent_image_id) REFERENCES ai_images(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ---------------------------------------------------------------------------
-- Per-user daily generation counters (usage limiting / billing awareness)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ai_usage (
  id                INTEGER PRIMARY KEY AUTO_INCREMENT,
  user_id           INTEGER NOT NULL,
  usage_date        DATE NOT NULL,
  images_generated  INTEGER NOT NULL DEFAULT 0,
  neurons_estimated INTEGER NOT NULL DEFAULT 0,
  created_at        TEXT NOT NULL,
  updated_at        TEXT NOT NULL,
  UNIQUE KEY uq_ai_usage_user_date (user_id, usage_date),
  FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ---------------------------------------------------------------------------
-- Global daily generation counter (platform-wide abuse / cost control)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ai_daily_global (
  usage_date        DATE NOT NULL PRIMARY KEY,
  images_generated  INTEGER NOT NULL DEFAULT 0,
  neurons_estimated INTEGER NOT NULL DEFAULT 0,
  created_at        TEXT NOT NULL,
  updated_at        TEXT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ---------------------------------------------------------------------------
-- AI feature settings (non-secret; secrets live in environment variables)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ai_settings (
  setting_key   VARCHAR(80) NOT NULL PRIMARY KEY,
  setting_value TEXT,
  updated_at    TEXT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT IGNORE INTO schema_version (version) VALUES (11);
