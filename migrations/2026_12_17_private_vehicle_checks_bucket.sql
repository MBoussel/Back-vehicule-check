-- Store vehicle checks, signatures and driving-licence photos in a private bucket.
-- The backend uses the Supabase service-role key and issues short-lived signed URLs
-- only after the application's own authentication and ownership checks.
-- Intentionally do not add storage.objects policies for direct client access.
UPDATE storage.buckets
SET
    public = false,
    file_size_limit = 10485760,
    allowed_mime_types = ARRAY['image/jpeg', 'image/png', 'image/webp']
WHERE id = 'vehicle-checks';
