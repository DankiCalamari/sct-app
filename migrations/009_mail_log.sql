-- SCT v9: IMAP/SMTP mail log for inbound and outbound messages.

CREATE TABLE IF NOT EXISTS email_messages (
  id          INTEGER PRIMARY KEY AUTO_INCREMENT,
  message_id  VARCHAR(255) NOT NULL UNIQUE,
  direction   VARCHAR(10) NOT NULL,
  from_email  VARCHAR(255),
  to_email    VARCHAR(255),
  subject     VARCHAR(500),
  body        LONGTEXT,
  ticket_id   INTEGER,
  customer_id INTEGER,
  status      VARCHAR(20) NOT NULL DEFAULT 'pending',
  error       LONGTEXT,
  created_at  TEXT NOT NULL,
  INDEX idx_email_messages_ticket (ticket_id),
  INDEX idx_email_messages_status (status),
  FOREIGN KEY (ticket_id) REFERENCES tickets(id) ON DELETE SET NULL,
  FOREIGN KEY (customer_id) REFERENCES customers(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT INTO schema_version (version) VALUES (9);
