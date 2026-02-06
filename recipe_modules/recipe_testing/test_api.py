# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import datetime
from collections.abc import Sequence
from typing import Any

from google.protobuf import timestamp_pb2

from recipe_engine import recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.go.chromium.org.luci.buildbucket.proto import (
    builder_common as builder_common_pb2,
)
from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.go.chromium.org.luci.led.job import job as job_pb2
from PB.recipe_modules.fuchsia.recipe_testing import options as options_pb2

ONE_DAY = int(datetime.timedelta(days=1).total_seconds())
MAX_BUILD_AGE_SECONDS = int(datetime.timedelta(days=28).total_seconds())

DEFAULT_COMMIT_QUEUE_CFGS = {
    "default": """
    submit_options: {
      max_burst: 4
      burst_delay: {
        seconds: 480
      }
    }

    config_groups: {
      gerrit: {
        url: "https://fuchsia-review.googlesource.com"
        projects: {
          name: "cobalt"
          ref_regexp: "refs/heads/.+"
        }
      }

      verifiers: {
        gerrit_cq_ability: {
          committer_list: "project-fuchsia-committers"
          dry_run_access_list: "project-fuchsia-tryjob-access"
        }
        tryjob: {
          builders: {
            name: "fuchsia/try/cobalt-x64-linux"
          }
        }
      }
    }

    config_groups: {
      gerrit: {
        url: "https://fuchsia-review.googlesource.com"
        projects: {
          name: "docs"
          ref_regexp: "refs/heads/.+"
        }
      }

      verifiers: {
        gerrit_cq_ability: {
          committer_list: "project-fuchsia-committers"
          dry_run_access_list: "project-fuchsia-tryjob-access"
        }
        tryjob: {
          builders: {
            name: "fuchsia/try/doc-checker"
            experiment_percentage: 100
          }
          builders: {
            name: "fuchsia/try/secret-tryjob"
            result_visibility: COMMENT_LEVEL_RESTRICTED
          }
        }
      }
    }

    config_groups: {
      gerrit: {
        url: "https://fuchsia-review.googlesource.com"
        projects: {
          name: "fuchsia"
          ref_regexp: "refs/heads/.+"
        }
      }
      verifiers: {
        gerrit_cq_ability: {
          committer_list: "project-fuchsia-committers"
          dry_run_access_list: "project-fuchsia-tryjob-access"
        }
        tree_status: {
          url: "https://fuchsia-stem-status.appspot.com"
        }

        tryjob: {
          builders: {
            name: "fuchsia/try/core.arm64-debug"
          }
          builders: {
            name: "fuchsia/try/core.x64-debug"
          }
        }
      }
    }
    """,
    "recipes-only": """
    submit_options: {
      max_burst: 4
      burst_delay: {
        seconds: 480
      }
    }

    config_groups: {
      gerrit: {
        url: "https://fuchsia-review.googlesource.com"
        projects: {
          name: "cobalt"
          ref_regexp: "refs/heads/.+"
        }
      }

      verifiers: {
        gerrit_cq_ability: {
          committer_list: "project-fuchsia-committers"
          dry_run_access_list: "project-fuchsia-tryjob-access"
        }
        tryjob: {
          builders: {
            name: "fuchsia/try/recipes"
          }
        }
      }
    }
    """,
    "only-fuchsia-debug": """
    submit_options: {
      max_burst: 4
      burst_delay: {
        seconds: 480
      }
    }

    config_groups: {
      gerrit: {
        url: "https://fuchsia-review.googlesource.com"
        projects: {
          name: "fuchsia"
          ref_regexp: "refs/heads/.+"
        }
      }
      verifiers: {
        gerrit_cq_ability: {
          committer_list: "project-fuchsia-committers"
          dry_run_access_list: "project-fuchsia-tryjob-access"
        }
        tree_status: {
          url: "https://fuchsia-stem-status.appspot.com"
        }

        tryjob: {
          builders: {
            name: "fuchsia/try/core.arm64-debug"
          }
          builders: {
            name: "fuchsia/try/core.x64-debug"
          }
        }
      }
    }
    """,
    "includable_only": """
    submit_options: {
      max_burst: 4
      burst_delay: {
        seconds: 480
      }
    }

    config_groups: {
      gerrit: {
        url: "https:xx//fuchsia-review.googlesource.com"
        projects: {
          name: "fuchsia"
          ref_regexp: "refs/heads/.+"
        }
      }
      verifiers: {
        gerrit_cq_ability: {
          committer_list: "project-fuchsia-committers"
          dry_run_access_list: "project-fuchsia-tryjob-access"
        }
        tree_status: {
          url: "https://fuchsia-stem-status.appspot.com"
        }

        tryjob: {
          builders: {
            name: "fuchsia/try/core.arm64-debug"
            includable_only: true
          }
        }
      }
    }
    """,
    "mode_allowlist": """
    config_groups: {
      verifiers: {
        tryjob: {
          builders: {
            name: "fuchsia/tricium/tricium"
            mode_allowlist: "ANALYZER_RUN"
          }
        }
      }
    }
    """,
    "location_filters": """
    config_groups: {
      verifiers: {
        tryjob: {
          builders: {
            name: "fuchsia/foo/foo"
            location_filters {
              path_regexp: "only-run-on-this-path"
            }
          }
          builders: {
            name: "fuchsia/foo/bar"
            location_filters {
              path_regexp: "don't-run-on-this-path"
              exclude: true
            }
          }
        }
      }
    }
    """,
    "empty": """
    submit_options: {
      max_burst: 4
      burst_delay: {
        seconds: 480
      }
    }

    config_groups: {
      gerrit: {
        url: "https://fuchsia-review.googlesource.com"
        projects: {
          name: "fuchsia"
          ref_regexp: "refs/heads/.+"
        }
      }
      verifiers: {
        gerrit_cq_ability: {
          committer_list: "project-fuchsia-committers"
          dry_run_access_list: "project-fuchsia-tryjob-access"
        }
        tree_status: {
          url: "https://fuchsia-stem-status.appspot.com"
        }
      }
    }
    """,
}


class RecipeTestingTestApi(recipe_test_api.RecipeTestApi):
    def project(
        self,
        name: str = "fuchsia",
        include_unrestricted: bool = True,
        cq_config_name: str = "commit-queue.cfg",
        **kwargs: Any,
    ) -> options_pb2.Project:
        return options_pb2.Project(
            name=name,
            include_unrestricted=include_unrestricted,
            cq_config_name=cq_config_name,
            **kwargs,
        )

    def options(
        self,
        projects: Sequence[options_pb2.Project] = (),
        use_buildbucket: bool = False,
        self_test_builder: str = "fuchsia/try/recipes",
        **kwargs: Any,
    ) -> recipe_test_api.TestData:
        if not projects:
            projects = [self.project()]
        if not use_buildbucket:
            kwargs.setdefault(
                "self_test_cl",
                "https://example-review.googlesource.com/c/example/+/123456",
            )
        return self.m.properties(
            recipe_testing_options=options_pb2.Options(
                projects=list(projects),
                use_buildbucket=use_buildbucket,
                self_test_builder=self_test_builder,
                **kwargs,
            )
        )

    def commit_queue_config_data(
        self,
        project: str,
        data_or_name: str = "default",
        config_name: str = "commit-queue.cfg",
    ) -> recipe_test_api.TestData:
        """Mock contents of a commit-queue.cfg file.

        Arguments:
            project (str): Name of the LUCI project.
            data_or_name (str): Name of an entry from
                `DEFAULT_COMMIT_QUEUE_CFGS`, or full mock data for a
                commit-queue.cfg file.
            config_name (str): Basename of the CQ config file.
        """
        data = DEFAULT_COMMIT_QUEUE_CFGS.get(data_or_name, data_or_name)
        return self.m.luci_config.mock_config(project, config_name, data)

    def build_data(
        self,
        name: str,
        recipe: str,
        age_seconds: int = ONE_DAY,
        cl_cached: bool = False,
        skip: bool = False,
        num_log_entries: int = 1,
        # used for both buildbucket build id and swarming task id.
        fake_id: int = 100,
        using_led: bool = True,
    ) -> recipe_test_api.TestData:
        # This time is taken from the time recipe_engine module. I see no way
        # of getting it programmatically.
        curr_time = 1337000000
        end_time = curr_time - age_seconds

        full_name = name
        project, bucket, name = full_name.split("/")

        orig_build = build_pb2.Build(id=fake_id, status=common_pb2.SUCCESS)
        orig_build.end_time.seconds = end_time
        orig_build.builder.project = project
        orig_build.builder.bucket = bucket
        orig_build.builder.builder = name
        orig_build.input.properties["recipe"] = recipe
        cl = orig_build.input.gerrit_changes.add()
        cl.host = "fuchsia-review.googlesource.com"
        cl.project = project

        result = self.m.buildbucket.simulated_search_results(
            [orig_build], f"get builders.{full_name}.buildbucket.search"
        )

        if skip or age_seconds > MAX_BUILD_AGE_SECONDS:
            return result

        job = job_pb2.Definition()
        build = self.m.buildbucket.ci_build_message(
            priority=34500,
            project=project,
            bucket=bucket,
            builder=name,
            on_backend=True,
        )
        build.input.properties["recipe"] = recipe

        # Don't inject test data for led steps when not using led, i.e. using
        # the Buildbucket scheduling codepath.
        if not using_led:
            return result

        # It's unrealistic for the get-builder response to have a task ID set,
        # but the only way of mocking the task ID returned by `led launch` is
        # to set the task ID on the input to `led launch`, which, for recipe
        # testing, is the `led get-builder` response.
        build.id = fake_id
        build.infra.backend.task.id.id = str(fake_id)

        job.buildbucket.bbagent_args.build.CopyFrom(build)
        result += self.m.led.mock_get_builder(
            job,
            project=project,
            bucket=bucket,
            builder=name,
        )

        if recipe != "recipes" and not cl_cached:
            result += self.m.gitiles.log(
                f"launch builds.{full_name}.log {cl.project}",
                "A",
                n=num_log_entries,
            )

        return result

    def no_build(self, name: str) -> recipe_test_api.TestData:
        return self.m.buildbucket.simulated_search_results(
            [], f"get builders.{name}.buildbucket.search"
        )

    def affected_recipes_data(
        self,
        affected_recipes: list[str],
        recipe_files: list[str] | None = None,
        changed_files: list[str] | None = None,
        error: str | None = None,
        invalid_recipes: Sequence[str] = (),
        step_name: str = "get_affected_recipes.recipes-analyze",
    ) -> recipe_test_api.TestData:
        if not recipe_files:
            recipe_files = ["foo", "fuchsia.py", "recipes.py", "sdk.expected"]
        res = self.step_data(
            "get_affected_recipes.ls-recipes",
            stdout=self.m.raw_io.output_text("".join(f"{x}\n" for x in recipe_files)),
        )

        if not changed_files:
            changed_files = [
                "recipes/fuchsia.py",
                "recipes/foo",
                "recipes/non_expected_json_file.json",
                "recipe_modules/foo/examples/full.expected/bar.json",
                "recipe_modules/foo/examples/full.py",
                "recipe_modules/foo/test_api.py",
            ]
        res += self.m.git.get_changed_files(
            "get_affected_recipes.git diff-tree",
            changed_files,
        )

        output = {
            "recipes": list(affected_recipes),
            "error": error or "",
            "invalidRecipes": list(invalid_recipes),
        }
        retcode = -1 if error else 0
        res += self.step_data(step_name, self.m.json.output(output), retcode=retcode)

        return res

    def existing_green_tryjobs(self, tryjobs: list[str]) -> recipe_test_api.TestData:
        search_results = []
        for builder_name in tryjobs:
            project, bucket, builder = builder_name.split("/")
            search_results.append(
                build_pb2.Build(
                    builder=builder_common_pb2.BuilderID(
                        project=project,
                        bucket=bucket,
                        builder=builder,
                    ),
                    create_time=timestamp_pb2.Timestamp(seconds=1527292217),
                )
            )
        return self.m.buildbucket.simulated_search_results(
            search_results,
            step_name="get builders.get green tryjobs",
        )

    def builder_id(self, name: str) -> builder_common_pb2.BuilderID:
        project, bucket, builder = name.split("/")
        return builder_common_pb2.BuilderID(
            project=project,
            bucket=bucket,
            builder=builder,
        )
