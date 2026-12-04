-- SCT v3: public website CMS, enquiry capture, customer accounts, notifications.
--
-- Applied once by db.apply_migrations() when version 3 is absent from
-- schema_version.  All statements are MySQL 8 compatible. Timestamps are
-- UTC ISO-8601 strings; render Australia/Melbourne only in the UI layer.

-- ---------------------------------------------------------------------------
-- Enquiry pipeline: extend the existing minimal enquiries table in place so
-- historic records and foreign keys are preserved.
-- ---------------------------------------------------------------------------
ALTER TABLE enquiries
  ADD COLUMN enquiry_ref       VARCHAR(32) NULL UNIQUE,
  ADD COLUMN first_name        VARCHAR(255) NULL,
  ADD COLUMN last_name         VARCHAR(255) NULL,
  ADD COLUMN email             VARCHAR(255) NULL,
  ADD COLUMN phone             VARCHAR(64) NULL,
  ADD COLUMN business_name     VARCHAR(255) NULL,
  ADD COLUMN enquiry_type      VARCHAR(40) NULL,
  ADD COLUMN device_type       VARCHAR(120) NULL,
  ADD COLUMN device_make       VARCHAR(255) NULL,
  ADD COLUMN device_model      VARCHAR(255) NULL,
  ADD COLUMN serial_number     VARCHAR(255) NULL,
  ADD COLUMN problem_description LONGTEXT NULL,
  ADD COLUMN urgency           VARCHAR(20) NULL,
  ADD COLUMN preferred_service VARCHAR(40) NULL,
  ADD COLUMN preferred_date    TEXT NULL,
  ADD COLUMN preferred_contact VARCHAR(20) NULL,
  ADD COLUMN location_suburb   VARCHAR(255) NULL,
  ADD COLUMN consent_privacy   INT NOT NULL DEFAULT 0,
  ADD COLUMN source_page       VARCHAR(255) NULL,
  ADD COLUMN status            VARCHAR(20) NOT NULL DEFAULT 'new',
  ADD COLUMN staff_notes       LONGTEXT NULL,
  ADD COLUMN updated_at        TEXT NULL,
  ADD INDEX idx_enquiries_status (status),
  ADD INDEX idx_enquiries_email (email);

-- ---------------------------------------------------------------------------
-- CMS: editable website content
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS site_settings (
  id            INTEGER PRIMARY KEY AUTO_INCREMENT,
  setting_key   VARCHAR(100) NOT NULL UNIQUE,
  setting_label VARCHAR(255) NOT NULL,
  setting_value LONGTEXT,
  updated_at    TEXT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS service_pages (
  id               INTEGER PRIMARY KEY AUTO_INCREMENT,
  slug             VARCHAR(120) NOT NULL UNIQUE,
  title            VARCHAR(255) NOT NULL,
  short_description TEXT,
  overview         LONGTEXT,
  common_problems  LONGTEXT,
  what_includes    LONGTEXT,
  what_to_expect   LONGTEXT,
  faq              LONGTEXT,
  meta_title       VARCHAR(255),
  meta_description TEXT,
  is_published     INT NOT NULL DEFAULT 1,
  sort_order       INT NOT NULL DEFAULT 0,
  updated_at       TEXT NOT NULL,
  INDEX idx_service_pages_published (is_published, sort_order)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS faqs (
  id           INTEGER PRIMARY KEY AUTO_INCREMENT,
  question     VARCHAR(500) NOT NULL,
  answer       LONGTEXT NOT NULL,
  category     VARCHAR(120),
  sort_order   INT NOT NULL DEFAULT 0,
  is_published INT NOT NULL DEFAULT 1,
  updated_at   TEXT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS service_areas (
  id          INTEGER PRIMARY KEY AUTO_INCREMENT,
  name        VARCHAR(120) NOT NULL UNIQUE,
  description TEXT,
  is_primary  INT NOT NULL DEFAULT 0,
  is_active   INT NOT NULL DEFAULT 1,
  sort_order  INT NOT NULL DEFAULT 0
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS website_pages (
  id               INTEGER PRIMARY KEY AUTO_INCREMENT,
  slug             VARCHAR(120) NOT NULL UNIQUE,
  title            VARCHAR(255) NOT NULL,
  body             LONGTEXT NOT NULL,
  meta_title       VARCHAR(255),
  meta_description TEXT,
  is_published     INT NOT NULL DEFAULT 1,
  review_required  INT NOT NULL DEFAULT 0,
  updated_at       TEXT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS content_blocks (
  id         INTEGER PRIMARY KEY AUTO_INCREMENT,
  block_key  VARCHAR(100) NOT NULL UNIQUE,
  title      VARCHAR(255),
  body       LONGTEXT,
  cta_label  VARCHAR(120),
  cta_url    VARCHAR(255),
  image_url  VARCHAR(500),
  updated_at TEXT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ---------------------------------------------------------------------------
-- Customer portal identities (kept entirely separate from staff users)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS customer_accounts (
  id              INTEGER PRIMARY KEY AUTO_INCREMENT,
  customer_id     INTEGER NOT NULL UNIQUE,
  email           VARCHAR(255) NOT NULL UNIQUE,
  password_hash   TEXT NOT NULL,
  email_verified  INT NOT NULL DEFAULT 0,
  verification_token VARCHAR(64) UNIQUE,
  reset_token     VARCHAR(64) UNIQUE,
  reset_expires   TEXT,
  status          VARCHAR(20) NOT NULL DEFAULT 'active',
  created_at      TEXT NOT NULL,
  last_login      TEXT,
  FOREIGN KEY (customer_id) REFERENCES customers(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Raw tokens are emailed to customers; only their SHA-256 hash is stored.
CREATE TABLE IF NOT EXISTS quote_access_tokens (
  id          INTEGER PRIMARY KEY AUTO_INCREMENT,
  quote_id    INTEGER NOT NULL,
  token_hash  VARCHAR(64) NOT NULL UNIQUE,
  purpose     VARCHAR(30) NOT NULL DEFAULT 'review',
  created_at  TEXT NOT NULL,
  expires_at  TEXT,
  used_at     TEXT,
  FOREIGN KEY (quote_id) REFERENCES quotes(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ---------------------------------------------------------------------------
-- Notifications / consent records
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS notifications (
  id            INTEGER PRIMARY KEY AUTO_INCREMENT,
  recipient     VARCHAR(255) NOT NULL,
  audience      VARCHAR(20) NOT NULL DEFAULT 'customer',
  channel       VARCHAR(20) NOT NULL DEFAULT 'email',
  template_key  VARCHAR(80) NOT NULL,
  subject       VARCHAR(255),
  body          LONGTEXT,
  status        VARCHAR(20) NOT NULL DEFAULT 'queued',
  related_type  VARCHAR(40),
  related_id    INTEGER,
  error         LONGTEXT,
  created_at    TEXT NOT NULL,
  sent_at       TEXT,
  INDEX idx_notifications_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS consent_records (
  id            INTEGER PRIMARY KEY AUTO_INCREMENT,
  customer_id   INTEGER,
  email         VARCHAR(255),
  consent_type  VARCHAR(60) NOT NULL,
  wording       LONGTEXT NOT NULL,
  channel       VARCHAR(30),
  session_ref   VARCHAR(255),
  ip_hash       VARCHAR(64),
  recorded_at   TEXT NOT NULL,
  FOREIGN KEY (customer_id) REFERENCES customers(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ---------------------------------------------------------------------------
-- Seed content. All text is editable in the admin Website section.
-- No prices, guarantees, testimonials, certifications or statistics are invented.
-- ---------------------------------------------------------------------------
INSERT IGNORE INTO site_settings (setting_key, setting_label, setting_value, updated_at) VALUES
  ('business_name', 'Business name', 'Sunset Country Tech', '2026-01-01T00:00:00+00:00'),
  ('abbreviation', 'Abbreviation', 'SCT', '2026-01-01T00:00:00+00:00'),
  ('email', 'Contact email', 'support@sunsetcountry.tech', '2026-01-01T00:00:00+00:00'),
  ('phone', 'Contact phone', '0415 474 056', '2026-01-01T00:00:00+00:00'),
  ('website', 'Public website', 'https://sunsetcountry.tech', '2026-01-01T00:00:00+00:00'),
  ('app_url', 'Internal application', 'https://app.sunsetcountry.tech', '2026-01-01T00:00:00+00:00'),
  ('location', 'Location', 'Mildura, Victoria, Australia', '2026-01-01T00:00:00+00:00'),
  ('hero_heading', 'Hero heading', 'Local tech repair and IT support across Mildura and Sunraysia.', '2026-01-01T00:00:00+00:00'),
  ('hero_subheading', 'Hero subheading', 'Technical problems, networks and everyday IT support — handled locally, explained clearly.', '2026-01-01T00:00:00+00:00'),
  ('hero_primary_cta', 'Primary button text', 'Request Support', '2026-01-01T00:00:00+00:00'),
  ('hero_secondary_cta', 'Secondary button text', 'Explore Our Services', '2026-01-01T00:00:00+00:00'),
  ('footer_note', 'Footer note', 'Local technology repair and IT support for households, small businesses and community organisations across the Sunraysia region.', '2026-01-01T00:00:00+00:00'),
  ('announcement', 'Site announcement', '', '2026-01-01T00:00:00+00:00');

INSERT IGNORE INTO service_areas (name, description, is_primary, is_active, sort_order) VALUES
  ('Mildura', 'Primary service area.', 1, 1, 1),
  ('Irymple', 'Served from Mildura.', 1, 1, 2),
  ('Red Cliffs', 'Served from Mildura.', 1, 1, 3),
  ('Merbein', 'Served from Mildura.', 1, 1, 4),
  ('Nichols Point', 'Served from Mildura.', 1, 1, 5),
  ('Buronga', 'Served from Mildura.', 0, 1, 6),
  ('Gol Gol', 'Served from Mildura.', 0, 1, 7),
  ('Wentworth', 'Served from Mildura.', 0, 1, 8);

INSERT IGNORE INTO content_blocks (block_key, title, body, cta_label, cta_url, image_url, updated_at) VALUES
  ('why_choose', 'Why choose Sunset Country Tech', 'Local support from a Mildura-based business.\nFriendly, plain-language service.\nPractical solutions, not jargon.\nTransparent communication about what is happening with your device.\nAffordable assistance for households, small businesses and community organisations.', '', '', '', '2026-01-01T00:00:00+00:00'),
  ('process', 'How it works', '1. Get in touch.\n2. Explain your problem.\n3. Receive an assessment.\n4. Approve any required quote.\n5. Get your device repaired or problem resolved.\n6. Receive your device or a service completion update.', '', '', '', '2026-01-01T00:00:00+00:00'),
  ('final_cta', 'Need a hand with technology?', 'Tell us what is going on and we will get back to you. You can request support, ask for a quote, or call us directly.', 'Request Support', '/support/request', '', '2026-01-01T00:00:00+00:00'),
  ('service_area_intro', 'Serving Mildura and the Sunraysia region', 'SCT supports customers across Mildura and surrounding towns. The availability of remote, workshop, collection and on-site services may depend on your location and the type of job.', '', '', '', '2026-01-01T00:00:00+00:00');

INSERT IGNORE INTO website_pages (slug, title, body, meta_title, meta_description, is_published, review_required, updated_at) VALUES
  ('about', 'About Sunset Country Tech', 'Sunset Country Tech is a local technology repair and IT support business based in Mildura, Victoria, serving the Sunraysia region.\n\nWe help households, small businesses and community organisations with networks, devices and everyday IT problems. Our focus is practical, friendly support and clear communication about what is happening with your technology.\n\nIf you need help, contact us and tell us what is going on.', 'About Sunset Country Tech | Mildura IT support', 'Learn about Sunset Country Tech, a local tech repair and IT support business in Mildura serving Sunraysia.', 1, 0, '2026-01-01T00:00:00+00:00'),
  ('privacy', 'Privacy Policy', 'This page is a draft for business review. Sunset Country Tech collects the information you provide through our website forms and customer portal so we can respond to enquiries, assess devices, provide quotes, schedule work and manage service records.\n\nWe do not sell your information. Access to customer records is restricted to authorised staff and is enforced in our systems.\n\nTo ask about your information or request access or correction, contact support@sunsetcountry.tech or call 0415 474 056.', 'Privacy Policy | Sunset Country Tech', 'How Sunset Country Tech handles customer information.', 1, 1, '2026-01-01T00:00:00+00:00'),
  ('terms', 'Terms and Conditions', 'This page is a draft for business review. These terms outline the general basis on which Sunset Country Tech provides information and responds to enquiries through this website.\n\nSubmitting an enquiry does not create an obligation for either party. Scope, pricing and any required approvals are confirmed with you before chargeable work proceeds.\n\nFor the full terms that apply to a particular job, refer to the quote and service terms provided for that job.', 'Terms and Conditions | Sunset Country Tech', 'General website terms for Sunset Country Tech.', 1, 1, '2026-01-01T00:00:00+00:00'),
  ('service-terms', 'Service Terms', 'This page is a draft for business review. Before work begins, SCT will explain the diagnosis, the proposed work and any quote requiring your approval.\n\nWhere a device is brought in for assessment, we will handle it with care and keep you informed. Device diagnostics can carry a risk of data loss, so we recommend you back up important data where possible before handing over a device.\n\nParts, warranty limitations and completion details are recorded on your quote and service report. Please contact us if anything is unclear.', 'Service Terms | Sunset Country Tech', 'Terms relating to repairs and IT services from Sunset Country Tech.', 1, 1, '2026-01-01T00:00:00+00:00'),
  ('remote-support-consent', 'Remote Support Consent', 'This page is a draft for business review. Remote support means SCT connects to your device over the internet to diagnose or resolve an issue.\n\nBefore a remote session starts, we will explain what we need to access and why. Remote access is only carried out with your permission for that session. You can stop the session at any time.\n\nTo record consent for a specific session, contact SCT on 0415 474 056 or email support@sunsetcountry.tech.', 'Remote Support Consent | Sunset Country Tech', 'Consent information for remote IT support sessions.', 1, 1, '2026-01-01T00:00:00+00:00');

INSERT IGNORE INTO faqs (question, answer, category, sort_order, is_published, updated_at) VALUES
  ('Where is Sunset Country Tech based?', 'We are based in Mildura, Victoria, and support customers across the Sunraysia region.', 'General', 1, 1, '2026-01-01T00:00:00+00:00'),
  ('Which areas do you service?', 'We prioritise Mildura, Irymple, Red Cliffs, Merbein, Nichols Point, Buronga, Gol Gol and Wentworth. Availability of remote, workshop, collection and on-site services may depend on location and job type.', 'General', 2, 1, '2026-01-01T00:00:00+00:00'),
  ('What kinds of devices do you work with?', 'We help with the home and business technology you rely on, including networks, devices and everyday IT problems.', 'Services', 3, 1, '2026-01-01T00:00:00+00:00'),
  ('How do I ask for a quote?', 'Use the Request a Quote form or mention that you would like a quote when you contact us. We will confirm the scope and any approval needed before chargeable work proceeds.', 'Quotes', 4, 1, '2026-01-01T00:00:00+00:00'),
  ('Do I need to back up my device before a repair?', 'We recommend backing up important data where possible before handing over a device, because diagnostics and repairs can carry a risk of data loss.', 'Repairs', 5, 1, '2026-01-01T00:00:00+00:00'),
  ('How will I know what is happening with my job?', 'We record updates on your service request. If you have a customer account, you can sign in to view your requests, quotes and appointments.', 'General', 6, 1, '2026-01-01T00:00:00+00:00');

-- ---------------------------------------------------------------------------
-- Service pages. Content comes from the advertised service list; nothing is
-- invented about pricing, turnaround times, qualifications or guarantees.
-- ---------------------------------------------------------------------------
INSERT IGNORE INTO service_pages (slug, title, short_description, overview, common_problems, what_includes, what_to_expect, faq, meta_title, meta_description, is_published, sort_order, updated_at) VALUES
  ('it-support', 'IT Support', 'General IT support and troubleshooting for home and work.', 'From one-off problems to ongoing headaches, SCT provides practical IT support and troubleshooting for households and organisations.', 'Computer troubleshooting, Windows support, printer problems, software errors, device setup, general technical issues.', 'Troubleshooting, diagnosis, practical fixes and clear explanations.', 'Describe the issue and where it happens. We will work out the most suitable way to help.', 'Do you offer on-site and remote help? Yes — availability depends on location and job type.', 'IT Support Mildura | Sunset Country Tech', 'Local IT support and troubleshooting in Mildura and Sunraysia.', 1, 5, '2026-01-01T00:00:00+00:00'),
  ('home-technology', 'Home Technology', 'Help with the technology around your home.', 'SCT helps households get their technology working together, from devices to home networks and printers.', 'Wi-Fi problems, printer issues, device setup, slow or unreliable home technology, connected-device confusion.', 'Assessment, setup assistance, troubleshooting and practical advice.', 'Tell us what is not working and we will help you work out the best approach.', 'Can you help set up a new device? Yes — contact us to discuss your setup.', 'Home Technology Help Mildura | Sunset Country Tech', 'Home technology assistance in Mildura and Sunraysia.', 1, 6, '2026-01-01T00:00:00+00:00'),
  ('network-and-wifi', 'Network & Wi-Fi', 'Diagnosis and troubleshooting for networks and Wi-Fi.', 'Reliable connectivity matters. SCT troubleshoots Wi-Fi and network problems for homes and small organisations.', 'Weak signal, dropouts, cannot connect, slow speeds, network configuration issues, printer sharing problems.', 'Network assessment, troubleshooting and configuration where appropriate.', 'Describe where the problem occurs and which devices are affected.', 'Do you cover on-site network visits? On-site availability depends on location and job type.', 'Wi-Fi & Network Troubleshooting Mildura | Sunset Country Tech', 'Wi-Fi and network troubleshooting in Mildura and Sunraysia.', 1, 7, '2026-01-01T00:00:00+00:00'),
  ('data-transfer-and-setup', 'Data Transfer & Setup', 'Moving data and setting up new devices.', 'SCT helps with data transfer, migration and device setup so you can keep working with less disruption.', 'Moving files to a new computer, device setup, operating system installation and recovery, migration assistance.', 'Assessment, transfer or setup work, and confirmation that everything is in place.', 'Tell us what you are moving from and to, and we will explain the approach.', 'Should I back up before a transfer? Yes — keep a copy of important data.', 'Data Transfer & Device Setup Mildura | Sunset Country Tech', 'Data transfer, migration and device setup in Mildura.', 1, 8, '2026-01-01T00:00:00+00:00'),
  ('remote-support', 'Remote Support', 'Support delivered over the internet where suitable.', 'For issues that can be resolved without a visit, SCT offers remote support, with your permission for each session.', 'Software problems, configuration issues, guidance, troubleshooting that can be done online.', 'Remote troubleshooting subject to your consent, with a clear record of the session.', 'We will explain what access is needed and ask for your permission before starting.', 'Can I stop a remote session? Yes — you can end the session at any time.', 'Remote IT Support Mildura | Sunset Country Tech', 'Remote IT support with consent for Mildura and Sunraysia customers.', 1, 9, '2026-01-01T00:00:00+00:00'),
  ('business-it-support', 'Business IT Support', 'Technology support for small businesses and community organisations.', 'SCT assists small businesses and community organisations with their everyday technology, without the corporate overhead.', 'Computer and device faults, network issues, setup, troubleshooting, general IT assistance.', 'Practical support, clear communication and service records for the work completed.', 'Tell us about your setup and the impact of the issue so we can prioritise appropriately.', 'Do you work with community organisations? Yes.', 'Small Business IT Support Mildura | Sunset Country Tech', 'Small business and community organisation IT support in Mildura.', 1, 10, '2026-01-01T00:00:00+00:00');

INSERT INTO schema_version (version) VALUES (3);
