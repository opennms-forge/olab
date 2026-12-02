---
sidebar_position: 1
---

# Pin the olab version

The wrapper runs the image tag from the first of these that is set:

1. the `OLAB_VERSION` environment variable,
2. a `.olab-version` file in the current directory,
3. the version the wrapper was released with.

Commit a `.olab-version` next to an experiment's spec, and a later rerun uses the same olab:

```sh
echo 0.1.0 > .olab-version
```

`olab --version` prints the version that runs.

## Run an image you built

To run your own changes, `make image` builds the image from a checkout of the repository.
Its tag is the `git describe` version, which `make print-VERSION` prints, for example `0.1.0-21-g6e96cec`.
Run the wrapper with `OLAB_VERSION` set to that tag to use it.
