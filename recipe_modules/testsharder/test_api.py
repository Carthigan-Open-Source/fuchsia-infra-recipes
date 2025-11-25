# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from recipe_engine import recipe_test_api

from .api import Shard


class TestsharderTestApi(recipe_test_api.RecipeTestApi):
    def shard(self, tests=("hello", "goodbye"), **kwargs):
        """Creates a Shard object representing a shard."""
        # The actual shard test schema has more fields than just "name", but
        # recipes don't care about any of those fields, so we just use the bare
        # minimum necessary to be somewhat realistic.
        kwargs.setdefault("skippable", False)
        kwargs["tests"] = [{"name": test_name} for test_name in tests]
        kwargs.setdefault("timeout_secs", 30 * 60)
        kwargs.setdefault("host_cpu", "x64")
        netboot = kwargs.pop("netboot", False)
        kwargs["expects_ssh"] = not netboot
        return Shard(**kwargs)

    def execute(self, step_name, shards):
        """Mocks the result from a call to execute.

        Args:
          step_name (str): The name of the step to mock.
          shards (seq[Shard]): A sequence of Shard objects that will be mocked in
            as the result for an execute call.
        """
        return self.step_data(
            step_name,
            self.m.json.output([self.shard_to_dict(shard) for shard in shards]),
        )

    def shard_to_dict(self, shard):
        """Returns a JSON-compatible dict representing the Shard.

        The format follows the format os testsharder.Shard found here:
        https://fuchsia.googlesource.com/fuchsia/+/main/tools/integration/testsharder/shard.go
        """
        env = {"dimensions": shard.dimensions}
        if shard.service_account:
            env["service_account"] = shard.service_account
        if not shard.expects_ssh:
            env["netboot"] = True
        return {
            "name": shard.name,
            "skippable": shard.skippable,
            "tests": shard.tests,
            "environment": env,
            "deps": shard.deps + ("linux_x64/botanist", "linux_x64/ssh"),
            "timeout_secs": shard.timeout_secs,
            "summary_if_skipped": shard.summary_if_skipped,
            "expects_ssh": shard.expects_ssh,
            "is_boot_test": shard.is_boot_test,
            "cipd_packages": [
                {
                    "name": "emu_package",
                    "version": "emu_version",
                    "subdir": "emu/bin",
                },
                {
                    "name": "edk2_package",
                    "version": "edk2_version",
                    "subdir": "edk2",
                },
            ],
            "bot_dimensions": {"pool": "fuchsia.tests"},
            "base_command": ["./linux_x64/botanist", "-level", "debug", "run"],
            "relative_cwd": "out/not-default",
            "tests_json": shard.name + "_tests.json",
            "botanist_config": "botanist.config.json",
            "host_cpu": shard.host_cpu,
            "env_prefixes": {"PATH": ["out/not-default/linux_x64"]},
        }
