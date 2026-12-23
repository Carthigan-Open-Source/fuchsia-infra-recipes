# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""
Recipe to build GCE images with Packer.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.salt_packer import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    git as git_module,
    git_checkout as git_checkout_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    file as file_module,
    futures as futures_module,
    path as path_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    context: context_module.API
    file: file_module.API
    futures: futures_module.API
    git: git_module.API
    git_checkout: git_checkout_module.API
    path: path_module.API
    raw_io: raw_io_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    file: file_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API


PROPERTIES = InputProperties
TEMPLATE_SUFFIX = ".packer.generated.json"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    salt_path, revision = api.git_checkout(props.repo)

    # Get a short revision, image names must be < 64 characters
    with api.context(cwd=salt_path):
        revision = api.git(
            "git rev-parse",
            "rev-parse",
            "--short",
            revision,
            stdout=api.raw_io.output_text(),
        ).stdout.rstrip()

    packer_dir = salt_path / "packer"
    template_paths = api.file.glob_paths(
        "find packer templates", packer_dir, "*" + TEMPLATE_SUFFIX
    )

    env = {
        # Disable update checks.
        "CHECKPOINT_DISABLE": "1",
        # Enable verbose logging.
        "PACKER_LOG": "1",
        # Disable color in logging.
        "PACKER_NO_COLOR": "1",
        # Point Packer to the shared directory where Salt pre-installed the plugins.
        "PACKER_CONFIG_DIR": "/opt/packer_config",
    }

    with api.context(env=env, cwd=salt_path):
        builds = []
        for template_path in template_paths:
            api.step(
                "packer validate",
                [
                    "packer",
                    "validate",
                    "-var",
                    f"revision={revision}",
                    template_path,
                ],
            )
            builds.append(
                api.futures.spawn(
                    do_packer_builder,
                    api,
                    revision,
                    props.dry_run,
                    template_path,
                )
            )
        api.futures.wait(builds)
        if any(not build.result() for build in builds):
            raise api.step.StepFailure("BUILDS FAILED")


def do_packer_builder(
    api: DEPS,
    revision: str,
    dry_run: bool,
    template_path: config_types.Path,
) -> bool:
    build = api.path.basename(template_path).replace(TEMPLATE_SUFFIX, "")
    with api.step.nest(build):
        result = api.step(
            "packer build",
            [
                "packer",
                "build",
                "-var",
                f"revision={revision}",
                "-var",
                f"dry_run={str(dry_run).lower()}",
                "-var",
                "use_internal_ip=true",
                f"-only={build}",
                template_path,
            ],
            stdout=api.raw_io.output_text(),
            ok_ret="any",
            # By default recipe_engine assigns a `cost` of 500 mCPU per step,
            # this limits our parallelism to 2*NUM_CORES but these steps are
            # simply waiting 99% of the time we can run far more in parallel.
            cost=api.step.ResourceCost(0, 0, 0, 0),
        )
        output = result.stdout
        result.presentation.logs["output"] = output.splitlines()

        if result.retcode == 0:
            return True

        if dry_run:
            for line in output.splitlines():
                if "Skipping image creation" in line:
                    result.presentation.step_text = "DRYRUN SUCCEEDED"
                    return True
            result.presentation.step_text = "DRYRUN FAILED"
        result.presentation.status = api.step.FAILURE
        failures_regex = re.compile(
            f"(\\s*ID:\\s(.*?\n).*?Result:\\sFalse\n.*?Changes:.*?)\n\\s*{build}:\\s-{{10}}",
            re.DOTALL | re.MULTILINE,
        )
        for f in re.findall(failures_regex, output):
            result.presentation.logs[f[1]] = f[0].splitlines()
        return False


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    state_failures = """
     fail: ----------
     fail:           ID: /etc/systemd/system/gce-provider-start-agent.service
     fail:     Function: file.managed
     fail:       Result: False
     fail:      Comment: The following requisites were not found:
     fail:                                  require:
     fail:                                      user: swarming_use
     fail:      Started: 01:13:41.861499
     fail:     Duration: 0.028 ms
     fail:      Changes:
     fail: ----------
     fail:           ID: gce-provider-start-agent
     fail:     Function: service.enabled
     fail:       Result: False
     fail:      Comment: One or more requisite failed: luci.gce_provider./etc/systemd/system/gce-provider-start-agent.service
     fail:      Started: 01:13:41.862762
     fail:     Duration: 0.017 ms
     fail:      Changes:
     fail: ----------
     fail:           ID: curl
     fail:     Function: pkg.installed
     fail:       Result: True
     fail:      Comment: All specified packages are already installed
     fail:      Started: 01:13:41.868646
     fail:     Duration: 688.753 ms
     fail:      Changes:
     fail: ----------
     """

    repo = "https://fuchsia.googlesource.com/infra/salt"
    yield (
        api.buildbucket_util.test("ci_failure", status="FAILURE", git_repo=repo)
        + api.properties(InputProperties(repo=repo, dry_run=False))
        + api.step_data(
            "find packer templates",
            api.file.glob_paths(
                [
                    "pass.packer.generated.json",
                    "fail.packer.generated.json",
                ]
            ),
        )
        + api.step_data("pass.packer build", retcode=0)
        + api.step_data(
            "fail.packer build",
            api.raw_io.stream_output_text(state_failures),
            retcode=1,
        )
    )

    yield (
        api.buildbucket_util.test("ci_success", git_repo=repo)
        + api.properties(InputProperties(repo=repo, dry_run=False))
        + api.step_data(
            "find packer templates",
            api.file.glob_paths(
                [
                    "pass.packer.generated.json",
                ]
            ),
        )
        + api.step_data("pass.packer build", retcode=0)
    )

    yield (
        api.buildbucket_util.test("try_failure", status="FAILURE", git_repo=repo)
        + api.properties(InputProperties(repo=repo, dry_run=True))
        + api.step_data(
            "find packer templates",
            api.file.glob_paths(
                [
                    "pass.packer.generated.json",
                    "fail.packer.generated.json",
                ]
            ),
        )
        + api.step_data("pass.packer build", retcode=0)
        + api.step_data(
            "fail.packer build",
            api.raw_io.stream_output_text(state_failures),
            retcode=1,
        )
    )

    yield (
        api.buildbucket_util.test("try_success", tryjob=True, git_repo=repo)
        + api.properties(InputProperties(repo=repo, dry_run=True))
        + api.step_data(
            "find packer templates",
            api.file.glob_paths(
                [
                    "pass.packer.generated.json",
                ]
            ),
        )
        + api.step_data(
            "pass.packer build",
            api.raw_io.stream_output_text("Skipping image creation..."),
            retcode=1,
        )
    )
