# Reproduction

versions contains "spec" equal to "1.0", plus "prompt" and "reference"
equal to the first 12 lowercase hexadecimal characters of SHA-256 of the
scenario prompt.md and fixture/reference.md bytes respectively. Read those
inputs at runtime, even on prebuilt runs. Repeating with a new label and the
same inputs must preserve score, components, verdict, versions and seed.
