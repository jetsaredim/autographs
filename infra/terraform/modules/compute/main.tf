moved {
  from = oci_core_instance.runtime[0]
  to   = oci_core_instance.runtime
}

resource "oci_core_instance" "runtime" {
  availability_domain = var.availability_domain
  compartment_id      = var.compartment_id
  display_name        = "${var.name_prefix}-vm"
  shape               = var.shape

  dynamic "shape_config" {
    for_each = endswith(lower(var.shape), ".flex") ? [1] : []

    content {
      ocpus         = var.ocpus
      memory_in_gbs = var.memory_in_gbs
    }
  }

  create_vnic_details {
    subnet_id        = var.subnet_id
    assign_public_ip = "true"
    nsg_ids          = var.nsg_ids
    hostname_label   = var.project_name
  }

  source_details {
    source_type             = "image"
    source_id               = var.image_ocid
    boot_volume_size_in_gbs = var.boot_volume_size_gbs
  }

  metadata = {
    ssh_authorized_keys = join("\n", var.ssh_public_keys)
  }

  freeform_tags = var.tags

  lifecycle {
    # Platform image drift should not replace the VM automatically. Recreate
    # the runtime instance explicitly when intentionally taking a new base image.
    ignore_changes = [
      source_details[0].source_id,
      # OCI accepts this metadata only at launch. Ansible adds keys on an existing VM.
      metadata["ssh_authorized_keys"],
    ]

    precondition {
      condition     = var.availability_domain != ""
      error_message = "availability_domain must be set for the runtime instance."
    }

    precondition {
      condition     = var.subnet_id != null
      error_message = "subnet_id must be available for the runtime instance."
    }

    precondition {
      condition     = var.image_ocid != ""
      error_message = "Provide runtime_image_ocid or ensure the Oracle Linux image lookup returns an image for the runtime instance."
    }

    precondition {
      condition     = length(var.ssh_public_keys) > 0
      error_message = "At least one SSH public key is required for the runtime instance."
    }
  }
}
