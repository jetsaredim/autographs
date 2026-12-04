use std::io::{self, Read};
use std::process::ExitCode;

use argon2::{Params, PasswordHash};

fn valid_admin_hash(candidate: &str) -> bool {
    let Ok(hash) = PasswordHash::new(candidate) else {
        return false;
    };
    let Ok(params) = Params::try_from(&hash) else {
        return false;
    };

    hash.algorithm.as_str() == "argon2id"
        && hash.version == Some(19)
        && hash.salt.is_some()
        && hash.hash.is_some()
        // Bound the work performed for each login on the controller VM.
        && params.m_cost() <= 64 * 1024
        && params.t_cost() <= 6
        && params.p_cost() <= 4
}

fn main() -> ExitCode {
    let mut candidate = String::new();
    if io::stdin().read_to_string(&mut candidate).is_ok() && valid_admin_hash(&candidate) {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use autographs_controller::auth::hash_password;

    #[test]
    fn accepts_a_hash_generated_by_the_controller() {
        assert!(valid_admin_hash(&hash_password("test password").unwrap()));
    }

    #[test]
    fn rejects_invalid_encodings_and_parameters() {
        let valid = hash_password("test password").unwrap();
        for candidate in [
            valid.replace("argon2id", "argon2i"),
            valid.replace("v=19", "v=16"),
            valid.replace("m=19456", "m=4"),
            valid.replace("m=19456", "m=65537"),
            valid.replace("t=2", "t=7"),
            valid.replace("p=1", "p=5"),
            format!("{}$!!!", valid.rsplit_once('$').unwrap().0),
            valid.rsplit_once('$').unwrap().0.to_owned(),
            "$argon2id$v=19$m=19456,t=2,p=1$c2FsdA$YWJj".to_owned(),
        ] {
            assert!(!valid_admin_hash(&candidate));
        }
    }
}
