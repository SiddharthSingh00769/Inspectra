import random

def inspect(region_images, reference):

    decision = random.choice([
        "PASS",
        "FAIL",
        "REVIEW"
    ])

    return {
        "decision": decision,
        "defects": [],
        "model_version": "stub-v1"
    }