import json
import subprocess
import sys
from pathlib import Path


def read_images(env_path):
    keys = (
        "AUTOGRAPHS_CONTROLLER_IMAGE",
        "AUTOGRAPHS_CONTROLLER_DIGEST",
        "AUTOGRAPHS_PREVIOUS_CONTROLLER_IMAGE",
        "AUTOGRAPHS_PREVIOUS_CONTROLLER_DIGEST",
    )
    values = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if key in keys:
            if key in values:
                raise ValueError(f"Duplicate controller image field {key}")
            values[key] = value

    # Format the inspect output to avoid collecting the container's environment.
    inspected = subprocess.check_output(
        [
            "podman", "container", "inspect", "autographs-controller", "--format",
            "{{.State.Running}} {{.ImageName}} {{.ImageDigest}}",
        ],
        text=True,
        timeout=30,
    )
    running, image_name, image_digest = inspected.split()
    if running != "true":
        raise ValueError("The production controller container is not running")
    return {
        "running": [image_name, image_digest],
        "current": [values[keys[0]], values[keys[1]]],
        "previous": [values[keys[2]], values[keys[3]]],
    }


if __name__ == "__main__":
    print(json.dumps(read_images(Path(sys.argv[1]))))
