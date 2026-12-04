-- SCT v4: remove phone-repair offering.
--
-- The Trial account's public site was seeded with a phone-repair service page
-- and several "phones" phrases. SCT does not offer phone repairs, so remove
-- that content from existing deployments and keep future installs clean.
-- Contact phone numbers and phone-as-contact-method are NOT affected.

DELETE FROM service_pages WHERE slug = 'phone-repair';

UPDATE site_settings
SET setting_value = 'Computers, laptops, tablets, technical problems and everyday IT support — handled locally, explained clearly.',
    updated_at = '2026-11-18T00:00:00+00:00'
WHERE setting_key = 'hero_subheading';

UPDATE faqs
SET answer = 'We help with computers, laptops, tablets, and the home or business technology connected to them.',
    updated_at = '2026-11-18T00:00:00+00:00'
WHERE question = 'What kinds of devices do you work with?';

UPDATE website_pages
SET body = REPLACE(body, 'computers, phones, tablets', 'computers, laptops, tablets'),
    updated_at = '2026-11-18T00:00:00+00:00'
WHERE slug = 'about';

INSERT INTO schema_version (version) VALUES (4);
