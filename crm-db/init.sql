-- CRM BionicPRO: клиенты и проданные протезы.
-- Клиент связан с учетной записью по логину (preferred_username в токене Keycloak).

CREATE TABLE customers (
    id          serial PRIMARY KEY,
    username    text NOT NULL UNIQUE,
    full_name   text NOT NULL,
    email       text NOT NULL,
    phone       text,
    country     char(2) NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE prostheses (
    id             serial PRIMARY KEY,
    serial_number  text NOT NULL UNIQUE,
    customer_id    integer NOT NULL REFERENCES customers (id),
    model          text NOT NULL,
    limb_side      text NOT NULL CHECK (limb_side IN ('left', 'right')),
    installed_at   date NOT NULL
);

CREATE INDEX prostheses_customer_idx ON prostheses (customer_id);

INSERT INTO customers (username, full_name, email, phone, country) VALUES
    ('prothetic1', 'Prothetic One', 'prothetic1@example.com', '+7 900 000-00-01', 'RU'),
    ('prothetic2', 'Prothetic Two', 'prothetic2@example.com', '+7 900 000-00-02', 'RU'),
    ('prothetic3', 'Prothetic Three', 'prothetic3@example.com', '+7 900 000-00-03', 'RU'),
    ('john.doe', 'John Doe', 'john@example.com', NULL, 'KZ'),
    ('alex.johnson', 'Alex Johnson', 'alex@example.com', NULL, 'KZ');

INSERT INTO prostheses (serial_number, customer_id, model, limb_side, installed_at)
SELECT v.serial_number, c.id, v.model, v.limb_side, v.installed_at::date
FROM (VALUES
    ('BP-0001', 'prothetic1', 'BionicHand X2', 'right', '2025-03-14'),
    ('BP-0002', 'prothetic1', 'BionicHand X2', 'left', '2025-09-02'),
    ('BP-0003', 'prothetic2', 'BionicHand S1', 'right', '2024-11-20'),
    ('BP-0004', 'prothetic3', 'BionicHand S1', 'left', '2026-06-10'),
    ('BP-0005', 'john.doe', 'BionicHand X2', 'right', '2025-05-05'),
    ('BP-0006', 'alex.johnson', 'BionicHand S1', 'right', '2025-12-01')
) AS v (serial_number, username, model, limb_side, installed_at)
JOIN customers c ON c.username = v.username;

-- Учетная запись ETL: только чтение, без права изменять данные CRM.
CREATE ROLE etl_reader LOGIN PASSWORD 'etl_reader_password';
GRANT CONNECT ON DATABASE crm TO etl_reader;
GRANT USAGE ON SCHEMA public TO etl_reader;
GRANT SELECT ON customers, prostheses TO etl_reader;
