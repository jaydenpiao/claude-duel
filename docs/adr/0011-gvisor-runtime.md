# ADR 0011: optional gVisor (runsc) runtime

Status: accepted (closes #43).

## Context
The Docker sandbox (ADR 0003) shares the host kernel. gVisor's `runsc` runs each container on a
user-space kernel, which puts a second boundary in front of the host kernel. It does not need
KVM, unlike Firecracker.

## Decision
- `docker_runtime` (`DUEL_DOCKER_RUNTIME`, for example `runsc`) adds `--runtime <name>` to the
  hardened `docker run` argv. All the other flags stay the same. The default is unset, which
  uses the daemon default (runc).
- When the runtime isn't registered with the daemon (`docker info` Runtimes), the arena logs a
  warning and falls back to the default runtime. The normal health self-test still gates the
  sandbox, so real-model matches still fail closed when Docker itself is broken.
- The name must match `^[a-z][a-z0-9_.-]*$`, so it can't inject extra flags.

## Consequences
- The host pids cgroup also counts gVisor's own threads. runsc did not start at `pids_limit` 16
  and ran out of memory at 24; the default of 32 works. A fork bomb still fails closed: the
  container dies and no flag leaks.
- CI runners register runsc (self-hosted runner setup, not in this repo, pin `20261123.1`), so
  `test_runsc_runtime_runs_hardened` and `test_runsc_oci_seccomp_denies_a_profile_syscall`
  run there; on hosts without runsc they skip.
- The arena's `seccomp.json` (Docker's default minus ptrace, `process_vm_readv`/`writev`
  and personality; ADR 0003 / S16-1) is enforced inside the gVisor sandbox when runsc
  loads the OCI profile (`--oci-seccomp`). From `release-20261123.1`
  ([#17846](https://github.com/google/gvisor/pull/17846)) that flag defaults to true, so a
  Docker runtime with empty `runtimeArgs` still applies the profile (confirmed on the box
  pin). Older runsc defaults it off: a host still on `20261026.0` with no
  `runtimeArgs` lets personality and other profile-denied syscalls succeed. Register the
  runtime with `"runtimeArgs": ["--oci-seccomp"]` so every pin enforces the profile.
  The self-hosted runner setup (not in this repo) writes that entry; live daemons need a
  reload after the file changes. The integration test checks that a profile-denied syscall
  returns EPERM under `runtime=runsc`.
- `release-20261123.2` (2026-11-28) is only the cherry-pick of
  [#18055](https://github.com/google/gvisor/pull/18055) / [#18033](https://github.com/google/gvisor/pull/18033)
  ("shim: keep the thread that starts a runsc command until it exits"). The self-hosted
  runner pin stays on `20261123.1` until that release is reviewed.
- Setup (from gvisor.dev): extract the release tarball into `/usr/local/bin`, then run
  `sudo runsc install` and reload dockerd.
