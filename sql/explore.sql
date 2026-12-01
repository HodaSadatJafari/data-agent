SELECT bookings.version() AS dataset_version;
SELECT bookings.now() AS dataset_reference_time;

SELECT table_name, table_type
FROM information_schema.tables
WHERE table_schema = 'bookings'
ORDER BY table_name;

SELECT count(*) AS bookings, min(book_date) AS first_booking,
       max(book_date) AS last_booking
FROM bookings.bookings;

SELECT count(*) AS flights, min(scheduled_departure) AS first_departure,
       max(scheduled_departure) AS last_departure
FROM bookings.flights;

SELECT country, count(*) AS airports
FROM bookings.airports
GROUP BY country
ORDER BY airports DESC, country
LIMIT 10;
