# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from recipe_engine import recipe_test_api

from .api import TESTSHARDER_STATS_PROPERTY, Shard


class TestsharderTestApi(recipe_test_api.RecipeTestApi):
    TESTSHARDER_STATS_PROPERTY = TESTSHARDER_STATS_PROPERTY

    def shard(
        self,
        tests: Iterable[str | Mapping[str, Any]] = ("hello", "goodbye"),
        **kwargs: Any,
    ) -> Shard:
        """Creates a Shard object representing a shard."""
        # The actual shard test schema has more fields than just "name"; callers
        # can pass a dict when a test needs extra fields (e.g. "run_algorithm").
        kwargs.setdefault("skippable", False)
        kwargs["tests"] = [
            dict(t) if isinstance(t, Mapping) else {"name": t} for t in tests
        ]
        kwargs.setdefault("timeout_secs", 30 * 60)
        kwargs.setdefault("host_cpu", "x64")
        kwargs.setdefault("env_name", "QEMU-x64")
        netboot = kwargs.pop("netboot", False)
        kwargs["expects_ssh"] = not netboot
        return Shard(**kwargs)

    def execute(
        self,
        step_name: str,
        shards: Iterable[Shard],
        testsharder_stats: Mapping[str, Any] | None = None,
    ) -> recipe_test_api.TestData:
        """Mocks the result from a call to execute.

        Args:
          step_name (str): The name of the step to mock.
          shards (seq[Shard]): A sequence of Shard objects that will be mocked in
            as the result for an execute call.
          testsharder_stats (dict): Optional shard stats JSON to mock for
            -stats-output-file.
        """
        data = self.m.json.output([self.shard_to_dict(shard) for shard in shards])
        if testsharder_stats is not None:
            data += self.m.json.output(
                dict(testsharder_stats), name="testsharder_stats"
            )
        return self.step_data(step_name, data)

    def shard_to_dict(self, shard: Shard) -> dict[str, Any]:
        """Returns a JSON-compatible dict representing the Shard.

        The format follows the format os testsharder.Shard found here:
        https://fuchsia.googlesource.com/fuchsia/+/main/tools/integration/testsharder/shard.go
        """
        env: dict[str, Any] = {"dimensions": shard.dimensions}
        if shard.service_account:
            env["service_account"] = shard.service_account
        if not shard.expects_ssh:
            env["netboot"] = True
        shard_dict = shard.to_jsonish()
        shard_dict["environment"] = env

        shard_dict["deps"].extend(["linux_x64/botanist", "linux_x64/ssh"])
        shard_dict["cipd_packages"] = [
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
        ]
        shard_dict["bot_dimensions"] = {"pool": "fuchsia.tests"}
        shard_dict["base_command"] = ["./linux_x64/botanist", "-level", "debug", "run"]
        shard_dict["relative_cwd"] = "out/not-default"
        shard_dict["tests_json"] = shard.name + "_tests.json"
        shard_dict["botanist_config"] = "botanist.config.json"
        shard_dict["env_prefixes"] = {"PATH": ["out/not-default/linux_x64"]}
        return shard_dict
