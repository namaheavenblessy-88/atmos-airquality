CREATE DATABASE IF NOT EXISTS atmos CHARACTER SET utf8mb4;
USE atmos;

CREATE TABLE IF NOT EXISTS users (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    username VARCHAR(60) NOT NULL,
    email VARCHAR(120) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    role ENUM('admin', 'operator', 'viewer') NOT NULL DEFAULT 'operator',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_users_username (username),
    UNIQUE KEY uq_users_email (email)
);

CREATE TABLE IF NOT EXISTS monitoring_sites (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    site_name VARCHAR(100) NOT NULL,
    city VARCHAR(80) NOT NULL,
    latitude DECIMAL(9, 6) NULL,
    longitude DECIMAL(9, 6) NULL,
    created_by BIGINT UNSIGNED NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_sites_user FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS assessments (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    reading_time DATETIME NOT NULL,
    pollutant VARCHAR(16) NOT NULL DEFAULT 'CO',
    predicted_value DOUBLE NULL,
    review_status ENUM('Pending', 'Verified', 'Flagged') NOT NULL DEFAULT 'Pending',
    reviewer_note VARCHAR(240) NULL,
    user_id BIGINT UNSIGNED NULL,
    site_id BIGINT UNSIGNED NULL,
    reviewed_by BIGINT UNSIGNED NULL,
    result_json JSON NOT NULL,
    readings_json JSON NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_reading_time (reading_time),
    INDEX idx_pollutant_time (pollutant, reading_time),
    CONSTRAINT fk_assessments_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL,
    CONSTRAINT fk_assessments_site FOREIGN KEY (site_id) REFERENCES monitoring_sites(id) ON DELETE SET NULL,
    CONSTRAINT fk_assessments_reviewer FOREIGN KEY (reviewed_by) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS field_notes (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    monitoring_area VARCHAR(80) NOT NULL,
    planned_action VARCHAR(180) NOT NULL,
    status ENUM('Pending', 'Verified', 'Closed') NOT NULL DEFAULT 'Pending',
    details VARCHAR(240) NULL,
    user_id BIGINT UNSIGNED NULL,
    site_id BIGINT UNSIGNED NULL,
    assessment_id BIGINT UNSIGNED NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    CONSTRAINT fk_notes_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL,
    CONSTRAINT fk_notes_site FOREIGN KEY (site_id) REFERENCES monitoring_sites(id) ON DELETE SET NULL,
    CONSTRAINT fk_notes_assessment FOREIGN KEY (assessment_id) REFERENCES assessments(id) ON DELETE SET NULL
);
