# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from recipe_engine import recipe_api

# X Desktop Group (XDG): these environment variables tell certain
# applications where to find config, cache, state files.
# Infra build environments are USER-less and HOME-less, so these
# can point to some temp dir.
XDG_ENV_VARS = [
    "HOME",
    "XDG_CACHE_HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_HOME",
    "XDG_STATE_HOME",
]


class BuildSandboxApi(recipe_api.RecipeApi):
    """Generic module for executing build commands hermetically inside a sandbox."""

    def run(
        self,
        step_name: str,
        cmd: list[str | recipe_api.Path],
        ro_mounts: list[str | recipe_api.Path] | None = None,
        rw_mounts: list[str | recipe_api.Path] | None = None,
        env: dict[str, str] | None = None,
        bpw=None,
        cwd: recipe_api.Path | None = None,
        use_sandboxing: bool = True,
        **kwargs,
    ):
        """Runs any build command inside an nsjail sandbox with optional credentials proxying.

        Args:
            step_name: Name of the recipe step.
            cmd: Command arguments to execute.
            ro_mounts: Optional list of read-only directories/files to mount.
            rw_mounts: Optional list of read-write directories/files to mount.
            env: Optional dictionary of environment variables.
            bpw: Optional BuildProxyWrapInstance. If provided, the sandbox runs
                with proxy socket directories mounted and credential proxying enabled.
            cwd: Optional Path to set the current working directory of the step.
            use_sandboxing: Whether to execute inside the nsjail container. If False,
                executes on the un-sandboxed host (with fallback environment setup).
            **kwargs: Extra arguments forwarded to the step.
        """
        sandbox_env = dict(env or {})

        # Override sandboxing to False on non-Linux, as nsjail is Linux-specific.
        if not self.m.platform.is_linux:
            use_sandboxing = False

        # If bpw is enabled, wrap the command with auth_wrapper.sh,
        # so that auth_wrapper.sh and socat execute correctly (either inside the
        # nsjail sandbox network namespace or directly on the fallback host).
        inner_cmd = bpw.auth_proxied_cmd(cmd) if bpw else cmd

        if not use_sandboxing:
            # Setup fallback XDG and HOME env vars for un-sandboxed/macOS steps.
            for env_var in XDG_ENV_VARS:
                sandbox_env[env_var] = sandbox_env.get(
                    "TMPDIR", str(self.m.path.cleanup_dir)
                )

            final_cmd = inner_cmd
            context_env = sandbox_env
        else:
            all_ro_mounts = list(ro_mounts or [])
            all_rw_mounts = list(rw_mounts or [])

            # If bpw is enabled, include its mounts
            if bpw:
                all_ro_mounts.extend(bpw.ro_mounts())
                all_rw_mounts.extend(bpw.rw_mounts())

            # Mount LUCI_CONTEXT to allow RBE and ResultStore proxies to authenticate inside the sandbox.
            luci_context_file = self.m.context.env.get("LUCI_CONTEXT")
            if luci_context_file:
                all_ro_mounts.append(luci_context_file)

            # Forward GCE_METADATA_HOST to support machine credentials inside the sandbox.
            gce_metadata_host = self.m.context.env.get("GCE_METADATA_HOST")
            if gce_metadata_host:
                sandbox_env["GCE_METADATA_HOST"] = gce_metadata_host

            # Ensure HOME and XDG_* environment variables are set to point to the
            # sandbox's /tmp dir, guaranteeing that tools behave hermetically inside the jail.
            for env_var in XDG_ENV_VARS:
                sandbox_env[env_var] = "$tmpdir"

            # Construct the sandboxed nsjail command
            final_cmd = self.m.nsjail.sandboxed_cmd(
                inner_cmd,
                env=sandbox_env,
                symlinks={
                    "/bin/bash": "/bin/sh",
                    "/proc/self/fd": "/dev/fd",
                    "/proc/self/fd/1": "/dev/stdout",
                },
                ro_mounts=[str(p) for p in all_ro_mounts if p],
                rw_mounts=[str(p) for p in all_rw_mounts if p],
                use_linux_tools=True,
                use_luci_git=True,
            )
            # For sandboxed execution, environmental overrides are fully encapsulated
            # inside final_cmd (by nsjail), so we don't need a parent context env.
            context_env = None

        with self.m.context(env=context_env, cwd=cwd):
            if bpw:
                return bpw.proxied_step(step_name, inner_cmd=final_cmd, **kwargs)
            else:
                return self.m.step(step_name, final_cmd, **kwargs)
