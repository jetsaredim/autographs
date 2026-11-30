mock_provider "oci" {
  override_during = plan

  mock_data "oci_identity_compartments" {
    defaults = {
      compartments = [{ id = "ocid1.compartment.oc1..fixture" }]
    }
  }

  mock_data "oci_database_autonomous_databases" {
    defaults = {
      autonomous_databases = []
    }
  }

  mock_resource "oci_vault_secret" {
    defaults = {
      current_version_number = "1"
    }
  }
}

mock_provider "porkbun" {}
mock_provider "cloudflare" {}

variables {
  tenancy_ocid             = "ocid1.tenancy.oc1..fixture"
  user_ocid                = "ocid1.user.oc1..fixture"
  fingerprint              = "00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00"
  private_key_path         = "/fixture"
  autographs_dns_record_id = "1"
  cloudflare_mode          = "off"
}

run "vault_only_bootstrap" {
  command = plan

  variables {
    bootstrap_runtime_secrets = true
  }

  plan_options {
    target = [oci_vault_secret.runtime]
  }

  assert {
    condition     = length(output.runtime_secret_ids) == 3
    error_message = "The targeted plan must expose the IDs used by the bootstrap script."
  }

  assert {
    condition     = length(output.runtime_secret_id_env_vars) == 0
    error_message = "Controller IDs must be withheld while the manual secrets are at version 1."
  }

  assert {
    condition     = length(oci_vault_secret.runtime["oracle_db_password"].rotation_config) == 0
    error_message = "The Vault-only plan must omit scheduled ADB password rotation."
  }
}

run "first_database_plan" {
  command = plan

  plan_options {
    target = [module.data_services.oci_database_autonomous_database.catalog]
  }

  override_resource {
    target          = oci_vault_secret.runtime["oracle_db_password"]
    override_during = plan
    values = {
      id                         = "ocid1.vaultsecret.oc1..generated"
      current_version_number     = "1"
      is_auto_generation_enabled = true
    }
  }

  override_resource {
    target          = module.data_services.oci_database_autonomous_database.catalog
    override_during = plan
    values = {
      id = "fixture-adb"
    }
  }

  assert {
    condition     = output.autonomous_database_id == "fixture-adb"
    error_message = "ADB must use the managed Vault secret before the manual secrets reach version 2."
  }

  assert {
    condition     = length(oci_vault_secret.runtime["oracle_db_password"].rotation_config) == 0
    error_message = "The first database plan must omit rotation until ADB exists."
  }
}

run "existing_database_rotation" {
  command = plan

  plan_options {
    target = [oci_vault_secret.runtime]
  }

  override_data {
    target          = data.oci_database_autonomous_databases.rotation_target
    override_during = plan
    values = {
      autonomous_databases = [
        { id = "ocid1.autonomousdatabase.oc1..fixture", db_name = "autographsdb" },
        { id = "ocid1.autonomousdatabase.oc1..other", db_name = "otherdb" },
      ]
    }
  }

  override_resource {
    target          = oci_vault_secret.runtime["admin_password_hash"]
    override_during = plan
    values          = { current_version_number = "2" }
  }

  override_resource {
    target          = oci_vault_secret.runtime["oracle_db_wallet_password"]
    override_during = plan
    values          = { current_version_number = "2" }
  }

  override_resource {
    target          = oci_vault_secret.runtime["oracle_db_password"]
    override_during = plan
    values = {
      current_version_number     = "1"
      is_auto_generation_enabled = true
    }
  }

  assert {
    condition     = length(output.runtime_secret_id_env_vars) == 3
    error_message = "Controller IDs must be available once both manual secrets are initialized."
  }

  assert {
    condition     = one(one(oci_vault_secret.runtime["oracle_db_password"].rotation_config).target_system_details).adb_id == "ocid1.autonomousdatabase.oc1..fixture"
    error_message = "Rotation must target the existing database with the expected DB name."
  }
}
