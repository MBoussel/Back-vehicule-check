-- Historical contracts keep NULL because their original creator is unknown.
ALTER TABLE public.rental_contracts
    ADD COLUMN IF NOT EXISTS created_by integer NULL
    REFERENCES public.users(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS ix_rental_contracts_created_by
    ON public.rental_contracts (created_by);
