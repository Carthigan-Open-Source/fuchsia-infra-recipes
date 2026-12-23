# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Code for testing recipes."""

from __future__ import annotations

import collections
import datetime
import fnmatch
import functools
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from google.protobuf import json_format as jsonpb, timestamp_pb2

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    builds_service as builds_service_pb2,
    common as common_pb2,
)
from PB.go.chromium.org.luci.cv.api.config.v2 import config as config_pb2
from PB.recipe_modules.fuchsia.recipe_testing import (
    options as options_pb2,
    properties as properties_pb2,
)

from RECIPE_MODULES.recipe_engine.led import api as led_api

if TYPE_CHECKING:
    from . import DEPS, TEST_API


class Build:
    _api: DEPS
    _name: str
    _led_data: led_api.LedApi.LedResult

    def __init__(
        self,
        api: DEPS,
        name: str,
        led_data: led_api.LedApi.LedResult,
    ) -> None:
        self._api = api
        self._name = name
        self._led_data = led_data

        build = led_data.result.buildbucket.bbagent_args.build
        self._infra_pb = build.infra

    def include_cl(self, cl: str) -> None:
        self._led_data = self._led_data.then("edit-gerrit-cl", cl)

    def include_recipe_bundle(self, path: config_types.Path | None = None) -> None:
        with self._api.context(cwd=path):
            self._led_data = self._led_data.then("edit-recipe-bundle")

    def use_realms(self) -> None:
        self._led_data = self._led_data.then(
            "edit",
            "-experiment",
            "luci.use_realms=true",
            "-experiment",
            "luci.non_production=false",
        )

    def set_properties(self, properties: Mapping[str, Any]) -> None:
        args = []
        for k, v in properties.items():
            args += ["-pa", f"{k}={self._api.json.dumps(v)}"]
        self._led_data = self._led_data.then("edit", *args)

    def launch(self) -> led_api.LedApi.LedLaunchData:
        assert self._led_data
        res = self._led_data.then("launch", "-modernize")
        return res.launch_result


def led_task_name(builder: str) -> str:
    """Returns the name to use for the led swarming task for the builder."""
    return f"recipes-cq:{builder}"


class RecipeTestingApi(recipe_api.RecipeApi):
    """API for running tests and processing test results."""

    m: DEPS
    test_api: TEST_API

    _recipe_depth: int
    enabled: bool
    max_build_age_seconds: int
    projects: tuple[str, ...]

    def __init__(
        self, props: properties_pb2.InputProperties, *args: Any, **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self._recipe_depth = props.recipe_depth
        self.enabled = props.enabled
        self.max_build_age_seconds = int(datetime.timedelta(days=28).total_seconds())
        self.projects = ("fuchsia",)

    def _get_affected_recipes(self, recipes_path: config_types.Path) -> set[str]:
        """Collect affected recipes.

        For now assume we care about all recipes.
        """

        with self.m.step.nest("get_affected_recipes") as parent_step:
            recipes_dir = recipes_path / "recipes"
            recipe_files = self.m.file.listdir(
                "ls-recipes", recipes_dir, recursive=True
            )

            all_recipes: list[str] = []
            for recipe_file in recipe_files:
                path = self.m.path.relpath(
                    self.m.path.realpath(recipe_file), self.m.path.realpath(recipes_dir)
                )
                # Files inside folders that end in ".resources" are never recipes.
                if str(self.m.path.dirname(path)).endswith(".resources"):
                    continue

                name, ext = self.m.path.splitext(path)
                if ext == ".py":
                    all_recipes.append(str(name))

            parent_step.logs["all recipes"] = all_recipes

            with self.m.context(cwd=recipes_path):
                changed_files = self.m.git.get_changed_files(commit="HEAD")
            parent_step.logs["changed files (raw)"] = changed_files

            def is_expected_json(path: str) -> bool:
                # We want to ignore expected JSON files--they won't affect how recipes
                # run. It's possible there are JSON files used as data for recipes
                # instead of as expected test outputs, so determine which files to
                # ignore very narrowly.
                return self.m.path.splitext(path)[1] == ".json" and str(
                    self.m.path.dirname(path)
                ).endswith(".expected")

            def is_python_test_file(path: str) -> bool:
                """Return True if this is a test file that we should ignore."""
                # We want to ignore test_api.py files--they won't affect how recipes
                # run in led, they only affect how recipes run in
                # './recipes test run', and we test that every time any recipe is
                # changed.
                if (
                    self.m.path.basename(path) == "test_api.py"
                    and self.m.path.dirname(self.m.path.dirname(path))
                    == "recipe_modules"
                ):
                    return True

                # Also ignore test definitions themselves. By convention these are
                # given the filename 'full.py' in Fuchsia, but there is no
                # guarantee this will remain the case.
                test_dir_names = ("tests", "examples")
                if (
                    self.m.path.splitext(path)[1] == ".py"
                    and self.m.path.basename(self.m.path.dirname(path))
                    in test_dir_names
                ):
                    return True

                return False

            def is_ignored_file(path: str) -> bool:
                return is_expected_json(path) or is_python_test_file(path)

            filtered_changed_files = [
                x for x in changed_files if not is_ignored_file(x)
            ]
            parent_step.logs["changed files (filtered)"] = filtered_changed_files or [
                "no changed files"
            ]

            res = self.m.step(
                "recipes-analyze",
                [
                    recipes_path / "recipes.py",
                    "analyze",
                    self.m.json.input(
                        {"recipes": all_recipes, "files": filtered_changed_files}
                    ),
                    self.m.json.output(),
                ],
            )

            affected_recipes = res.json.output["recipes"]

            def should_test_all_recipes(path: str) -> bool:
                globs = (
                    "infra/config/recipes.cfg",
                    # We particularly care about running CQ for fuchsia.proto changes.
                    "recipe_proto/*.proto",
                )
                return any(fnmatch.fnmatch(path, glob) for glob in globs)

            special_changed_files = [
                f for f in changed_files if should_test_all_recipes(f)
            ]
            if special_changed_files:
                step = self.m.step.empty("mark all recipes as affected")
                step.presentation.step_summary_text = (
                    "because these files were changed:"
                )
                step.presentation.step_text = "\n" + "\n".join(special_changed_files)
                affected_recipes = all_recipes

            parent_step.logs["affected recipes"] = affected_recipes

            # Skip running recipes in the `recipes/contrib` directory, because
            # they are generally lower-priority and not worth running by default
            # in recipes CQ.
            return {r for r in affected_recipes if not r.startswith("contrib/")}

    @functools.cache
    def _get_last_green_build(self, builder: str) -> build_pb2.Build | None:
        """Returns the build proto for a builder's most recent successful build.

        If no build younger than `self.max_build_age_seconds` is found, returns
        None.

        Args:
          builder: builder protobuf object
        """

        project, bucket, builder = builder.split("/")
        # "infra" is not returned by default, so we have to specify it.
        build = self.m.buildbucket_util.last_build(
            project, bucket, builder, status=common_pb2.SUCCESS
        )
        if not build:
            return None

        age_seconds = self.m.time.time() - build.end_time.seconds
        if age_seconds > self.max_build_age_seconds:
            return None
        return build

    def _create_led_build(
        self, orig_build: build_pb2.Build, self_test_cl: str
    ) -> Build:
        builder = orig_build.builder
        builder_lookup_name = f"{builder.project}/{builder.bucket}/{builder.builder}"
        # Using `led get-builder` instead of `led get-build` ensures that we
        # won't use an outdated version of the builder (e.g. with deprecated
        # dimensions).
        # By default the priority is increased by 10 (resulting in a "lower"
        # priority), but we want it to stay the same.
        # Retry because Buildbucket occasionally returns transient errors (e.g.
        # HTTP 500), and failing to launch one build fails the whole run.
        led_data = self.m.utils.retry(
            lambda: self.m.led(
                "get-builder",
                "-adjust-priority",
                "0",
                builder_lookup_name,
            ),
            max_attempts=3,
        )

        led_data = led_data.then("edit", "-name", led_task_name(builder.builder))
        build = Build(api=self.m, name=builder.builder, led_data=led_data)

        if orig_build.input.properties["recipe"] == "recipes":
            build.include_cl(self_test_cl)
        elif orig_build.input.gerrit_changes:
            orig_cl = orig_build.input.gerrit_changes[0]
            cl_id, patchset = self._get_latest_cl(orig_cl.host, orig_cl.project)
            # Setting the CL to a more recent CL helps avoid rebase errors, but
            # if unable to find a recent CL, fall back to the original build's
            # triggering CL. It usually works.
            if not cl_id:
                cl_id = orig_cl.change
                patchset = orig_cl.patchset
            assert patchset is not None
            url = f"https://{orig_cl.host}/c/{orig_cl.project}/+/{int(cl_id)}/{int(patchset)}"
            build.include_cl(url)
        build.set_properties(self._tryjob_properties())
        build.use_realms()

        return build

    @functools.cache
    def _get_latest_cl(
        self, gerrit_host: str, project: str
    ) -> tuple[int | None, int | None]:
        """Returns number and patchset for a project's most recently landed CL.

        Args:
          gerrit_host (str): E.g., fuchsia-review.googlesource.com
          project (str): The name of the project in gerrit, e.g. "fuchsia"

        Returns:
          A tuple of
          * The integer change number for the CL corresponding to the commit at
            the tip of the main branch.
          * The last patchset of that CL.
        """
        gitiles_host = gerrit_host.replace("-review", "")
        remote = f"https://{gitiles_host}/{project}"
        ref = self.m.git.get_default_remote_branch(remote)
        log = self.m.gitiles.log(remote, ref, limit=10, step_name=f"log {project}")

        for log_entry in log:
            commit_hash = log_entry["id"]
            step = self.m.gerrit.change_details(
                f"latest change details for {project}",
                commit_hash,
                query_params=("CURRENT_REVISION",),
                host=gerrit_host,
                test_data=cast(
                    recipe_test_api.RecipeTestApi, self.m.json.test_api
                ).output(
                    {
                        "_number": 12345,
                        "current_revision": "5" * 40,
                        "revisions": {"5" * 40: {"_number": 6}},
                    }
                ),
                ok_ret=(0, 1),
            )
            # A commit that is committed directly without code review won't have a
            # corresponding Gerrit CL, so fetching it will fail (which is fine, we'll
            # just skip it and try the next one).
            if step.retcode == 0:
                cl_number = step.json.output["_number"]
                rev = step.json.output["current_revision"]
                ps_number = step.json.output["revisions"][rev]["_number"]
                return (cl_number, ps_number)
        return None, None

    def run_lint(self, recipes_path: config_types.Path, allowlist: str = "") -> None:
        """Run lint on recipes.

        Args:
          recipes_path (Path): The path to the root of the recipes repo.
          allowlist (str): A regex of import names to allow.
        """
        args = ["lint"]
        if allowlist:
            args.extend(["--allowlist", allowlist])
        with self.m.context(cwd=recipes_path):
            self.m.step(
                "lint",
                cmd=[recipes_path / "recipes.py"] + args,
            )

    def run_unit_tests(self, recipes_path: config_types.Path) -> None:
        """Run the recipe unit tests."""
        with self.m.context(cwd=recipes_path):
            self.m.step(
                "test",
                cmd=[
                    recipes_path / "recipes.py",
                    "test",
                    "run",
                ],
            )

    def run_tests(
        self,
        recipes_path: config_types.Path,
        opts: options_pb2.Options,
    ) -> None:
        """Launch CQ builders.

        Args:
          recipes_path (Path): Path to recipes repo checkout.
          opts (Options proto): Options for running recipe tests.
        """
        assert opts.use_buildbucket != bool(opts.self_test_cl), (
            "self_test_cl is only valid for led-based testing"
        )

        # When run against a change to the recipes recipe, this is what the
        # swarming task stack should look like:
        #
        # * recipes.py from current recipe bundle, run against current CL
        # * recipes.py from current CL, run against opts.self_test_cl
        # * cobalt.py from current CL, run against current CL
        #
        # This works, but in case something goes wrong we need to make sure we
        # don't enter infinite recursion. We should never get to a third call to
        # recipes.py, so if we do we should exit.
        if self._recipe_depth >= 2:
            raise self.m.step.InfraFailure("recursion limit reached")

        builders = set()
        for project_config in opts.projects:
            project_builders = self._all_tryjobs(project_config)

            # Mapping from "<project>/<bucket>" to set of
            # "<project>/<bucket>/<builder>".
            excluded_builders = collections.defaultdict(set)
            for excluded_bucket in project_config.excluded_buckets:
                for full_builder in project_builders:
                    project, bucket, builder = full_builder.split("/")
                    if fnmatch.fnmatch(bucket, excluded_bucket):
                        excluded_builders[f"{project}/{bucket}"].add(full_builder)

            for excluded_builder in project_config.excluded_builders:
                for full_builder in project_builders:
                    project_bucket, builder = full_builder.rsplit("/", 1)
                    if fnmatch.fnmatch(builder, excluded_builder):
                        excluded_builders[project_bucket].add(full_builder)

            for project_bucket, excl_builders in excluded_builders.items():
                project_builders -= excl_builders
                with self.m.step.nest(
                    f"excluding {len(excl_builders)} builders from "
                    f"bucket {project_bucket}"
                ) as pres:
                    pres.step_summary_text = "\n".join(sorted(excl_builders))

            builders.update(project_builders)

        builders = sorted(builders)

        affected_recipes = self._get_affected_recipes(recipes_path=recipes_path)
        if not affected_recipes:
            return

        affected_builders = []
        recipes_is_affected = False

        with self.m.step.nest("get builders"), self.m.context(infra_steps=True):
            green_tryjobs = self._get_green_tryjobs(shadow=not opts.use_buildbucket)
            builders = [b for b in builders if b not in green_tryjobs]
            for builder in builders:
                with self.m.step.nest(builder) as presentation:
                    orig_build = self._get_last_green_build(builder)
                    if self._is_build_affected(
                        orig_build, affected_recipes, presentation
                    ):
                        assert orig_build is not None
                        # With recipe versioning, the `recipes` recipe is
                        # already tested in this invocation, so don't schedule
                        # any more `recipes` builds.
                        if orig_build.input.properties["recipe"] == "recipes":
                            recipes_is_affected = True
                            continue
                        affected_builders.append(builder)

        # If `affected_builders` is empty, but the current recipe was affected,
        # then we should schedule one self-test builder so we can still exercise
        # the scheduling codepath.
        if not affected_builders and recipes_is_affected:
            assert opts.self_test_builder
            affected_builders = [opts.self_test_builder]

        with self.m.step.nest("launch builds") as presentation:
            if not opts.use_buildbucket:
                build_ids = []

                for builder in affected_builders:
                    with self.m.step.nest(builder) as build_pres:
                        orig_build = self._get_last_green_build(builder)
                        assert orig_build is not None
                        build = self._create_led_build(orig_build, opts.self_test_cl)
                        build.include_recipe_bundle(recipes_path)
                        launched = build.launch()
                        build_ids.append(launched.build_id)
                        build_pres.links[launched.build_id] = (
                            f"https://ci.chromium.org/b/{launched.build_id}"
                        )

            else:
                builds = self.m.subbuild.launch(
                    builder_names=affected_builders,
                    extra_properties=self._tryjob_properties(),
                    presentation=presentation,
                    # Present tryjobs in Gerrit since they are effectively
                    # top-level builds.
                    hide_in_gerrit=False,
                    # Recipe testing launches a large number of builds and they all
                    # show up in Gerrit, so it's not necessary to aggregate all
                    # their test results into the parent build.
                    include_sub_invs=False,
                )
                build_ids = [str(b.build_id) for b in builds.values()]

            presentation.step_summary_text = f"launched {len(build_ids)} builds"

        with self.m.step.nest("collect builds"):
            results = self.m.subbuild.collect(
                build_ids=build_ids,
            )
            self.m.buildbucket_util.display_builds(
                "check builds",
                [cast(build_pb2.Build, b.build_proto) for b in results.values()],
                raise_on_failure=True,
            )

    def _is_build_affected(
        self,
        orig_build: build_pb2.Build | None,
        affected_recipes: set[str],
        presentation: recipe_api.StepPresentation,
    ) -> bool:
        if not orig_build:
            presentation.step_summary_text = "no recent builds found"
            return False

        recipe = orig_build.input.properties["recipe"]
        assert isinstance(recipe, str) and recipe

        is_recipe_affected = recipe in affected_recipes
        presentation.step_summary_text = "SELECTED" if is_recipe_affected else "skipped"
        presentation.logs["recipe_used"] = recipe
        return is_recipe_affected

    def _get_green_tryjobs(
        self, expiry_secs: int = 24 * 60 * 60, shadow: bool = False
    ) -> set[str]:
        """Return the set of tryjobs that are green on the current patchset.

        Args:
          expiry_secs (int): Do not return tryjobs which are older than this
            value in seconds.
          include_shadow (bool): Retrieve shadow builds launched
        """
        if shadow:
            orchestrators = self.m.buildbucket.search(
                builds_service_pb2.BuildPredicate(
                    builder=self.m.recipe_testing.test_api.builder_id(
                        self.m.buildbucket_util.full_builder_name(remove_shadow=True),
                    ),
                    gerrit_changes=list(self.m.buildbucket.build.input.gerrit_changes),
                    create_time=common_pb2.TimeRange(
                        start_time=timestamp_pb2.Timestamp(
                            seconds=int(self.m.time.time()) - expiry_secs,
                        ),
                    ),
                ),
                fields={"id"},
                step_name="get orchestrators",
                # buildbucket.search() mis-annotates test_data as a Callable
                # even though its implementation iterates over it directly.
                test_data=cast(
                    Any, [build_pb2.Build(id=881000), build_pb2.Build(id=882000)]
                ),
            )

            builds = []
            for orchestrator in orchestrators:
                orch_id = int(orchestrator.id)
                test_builds = [
                    build_pb2.Build(
                        id=orch_id + 1,
                        builder=self.m.recipe_testing.test_api.builder_id(
                            "fuchsia/try/core.arm64-asan"
                        ),
                        status=common_pb2.SUCCESS,
                    ),
                ]

                builds.extend(
                    self.m.buildbucket.search(
                        builds_service_pb2.BuildPredicate(
                            child_of=orchestrator.id,
                            include_experimental=True,
                            status=common_pb2.SUCCESS,
                        ),
                        fields={"builder"},
                        step_name=f"get green tryjobs ({orchestrator.id})",
                        # buildbucket.search() mis-annotates test_data as a
                        # Callable even though it iterates over it directly.
                        test_data=cast(Any, test_builds),
                    )
                )

        else:
            builds = self.m.buildbucket.search(
                builds_service_pb2.BuildPredicate(
                    gerrit_changes=list(self.m.buildbucket.build.input.gerrit_changes),
                    status=common_pb2.SUCCESS,
                    create_time=common_pb2.TimeRange(
                        start_time=timestamp_pb2.Timestamp(
                            seconds=int(self.m.time.time()) - expiry_secs,
                        ),
                    ),
                ),
                fields={"builder"},
                step_name="get green tryjobs",
            )

        # The builders in commit-queue.cfg will not be in shadow buckets, but
        # builds launched by led will be in shadow buckets. So if we're
        # including shadow buckets we need to remove the "shadow" part of the
        # bucket to compare to the commit-queue.cfg entries.
        return {
            self.m.buildbucket_util.full_builder_name(
                b.builder,
                remove_shadow=shadow,
            )
            for b in builds
        }

    def _tryjob_properties(self) -> dict[str, dict[str, Any]]:
        """Properties that should be set on each launched tryjob."""
        props = properties_pb2.InputProperties(
            # Signal to the launched build that it's being tested by this module.
            enabled=True,
            # Increment the recipe depth. This only has an effect on builds that
            # use this module.
            recipe_depth=self._recipe_depth + 1,
        )
        return {
            "$fuchsia/recipe_testing": jsonpb.MessageToDict(
                props, preserving_proto_field_name=True
            )
        }

    def _all_tryjobs(self, project_config: options_pb2.Project) -> set[str]:
        cfg = self.m.luci_config.commit_queue(
            project=project_config.name,
            config_name=project_config.cq_config_name or "commit-queue.cfg",
            allow_unknown_fields=True,
        )

        builders = set()

        config_groups = cfg.config_groups if cfg else []
        for group in config_groups:
            triggering_repos = set()
            for g in group.gerrit:
                gitiles_host = g.url.replace("-review", "")
                for p in g.projects:
                    triggering_repos.add(f"{gitiles_host}/{p.name}")

            # URLs in commit-queue.cfg and `included_repos` should all use
            # "https://" prefixes, so they should be comparable.
            if project_config.included_repos and not triggering_repos.intersection(
                project_config.included_repos
            ):
                continue

            for builder in group.verifiers.tryjob.builders:
                # Exclude experimental/optional builders.
                if builder.experiment_percentage or builder.includable_only:
                    continue

                # Exclude non-FULL_RUN builders.
                # mode_allowlist includes "FULL_RUN" by default.
                if "FULL_RUN" not in (builder.mode_allowlist or ("FULL_RUN",)):
                    continue

                if (
                    not project_config.include_unrestricted
                    and builder.result_visibility != config_pb2.COMMENT_LEVEL_RESTRICTED
                ):
                    continue
                if (
                    not project_config.include_restricted
                    and builder.result_visibility == config_pb2.COMMENT_LEVEL_RESTRICTED
                ):
                    continue

                # If the first location filter is not an exclude rule, then
                # the builder only runs on an allowlisted (likely very
                # small) set of file paths and should probably not be
                # included by default.
                if (
                    not project_config.include_path_filtered
                    and builder.location_filters
                    and not builder.location_filters[0].exclude
                ):
                    continue

                builders.add(builder.name)

        self.m.step.empty("all tryjobs").presentation.logs["tryjobs"] = sorted(builders)
        return builders
