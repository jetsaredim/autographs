use std::path::Path;

use sha2::{Digest, Sha256};

use crate::{config::ControllerConfig, oracle_connection, runtime_secrets};

const IDENTITY_QUERY: &str = "select sys_context('USERENV', 'DB_UNIQUE_NAME'),
    sys_context('USERENV', 'CON_NAME'), sys_context('USERENV', 'SERVICE_NAME'),
    sys_context('USERENV', 'NETWORK_PROTOCOL') from dual";

pub async fn database_identity(password_file: Option<&Path>) -> Result<String, &'static str> {
    let mut overrides = runtime_secrets::resolve_oracle_probe_secrets(password_file.is_none())
        .await
        .map_err(|_| "Could not resolve Oracle wallet probe credentials from OCI Vault")?;
    if overrides.oracle_db_password.is_none() {
        return Err("The Oracle wallet probe requires a database password from OCI Vault");
    }
    if let Some(path) = password_file {
        overrides.oracle_db_wallet_password = Some(read_password_file(path)?);
    }
    if overrides.oracle_db_wallet_password.is_none() {
        return Err("The Oracle wallet probe requires a wallet password");
    }

    let mut config = ControllerConfig::from_env_with_secret_overrides(overrides)
        .map_err(|_| "Could not configure the Oracle wallet probe")?;
    if config.oracle_wallet_dir.is_none() {
        return Err("The Oracle wallet probe requires a wallet directory");
    }
    let settings = oracle_connection::take_oracle_connection_settings(&mut config)
        .map_err(|_| "Could not configure the Oracle wallet probe connection")?;
    let connection = oracle_connection::connect_with_recovery(settings)
        .await
        .map_err(|_| "Could not connect to Oracle with the wallet being checked")?;
    tokio::task::spawn_blocking(move || {
        let row = connection
            .query_row(IDENTITY_QUERY, &[])
            .map_err(|_| "Could not read the connected Oracle service identity")?;
        let read_field = |index: usize| -> Result<String, &'static str> {
            row.get(index)
                .map_err(|_| "The connected Oracle service returned an incomplete identity")
        };
        identity_digest(
            &read_field(0)?,
            &read_field(1)?,
            &read_field(2)?,
            &read_field(3)?,
        )
    })
    .await
    .map_err(|_| "The Oracle wallet probe did not complete")?
}

fn read_password_file(path: &Path) -> Result<String, &'static str> {
    let password = std::fs::read_to_string(path)
        .map_err(|_| "Could not read the Oracle wallet probe password file")?;
    if password.trim().is_empty() {
        return Err("The Oracle wallet probe password file is empty");
    }
    Ok(password)
}

fn identity_digest(
    database: &str,
    container: &str,
    service: &str,
    protocol: &str,
) -> Result<String, &'static str> {
    if !protocol.trim().eq_ignore_ascii_case("tcps") {
        return Err("The Oracle wallet probe requires a secure Oracle connection");
    }
    let mut digest = Sha256::new();
    for value in [database, container, service] {
        let value = value.trim();
        if value.is_empty() || value.contains('\0') {
            return Err("The connected Oracle service returned an incomplete identity");
        }
        digest.update(value.as_bytes());
        digest.update([0]);
    }
    Ok(digest
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wallet_probe_distinguishes_database_container_and_service() {
        let expected = identity_digest("database", "container", "service", "TCPS").unwrap();
        assert_eq!(expected.len(), 64);
        assert_eq!(
            expected,
            identity_digest("database", "container", "service", "tcps").unwrap()
        );
        for (database, container, service) in [
            ("different", "container", "service"),
            ("database", "different", "service"),
            ("database", "container", "different"),
        ] {
            assert_ne!(
                expected,
                identity_digest(database, container, service, "tcps").unwrap()
            );
        }
    }

    #[test]
    fn wallet_probe_rejects_incomplete_or_unencrypted_connections() {
        assert!(identity_digest("database", "", "service", "tcps").is_err());
        assert!(identity_digest("database", "container", "service", "tcp").is_err());
    }
}
