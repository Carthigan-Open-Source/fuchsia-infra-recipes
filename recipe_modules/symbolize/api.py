# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api


class SymbolizeApi(recipe_api.RecipeApi):
  """Symbolizes logs."""

  _OUTPUT_JSON = 'symbolizer-output.json'
  LOG = 'symbolized_log.txt'

  def __call__(self,
               symbolize_tool,
               llvm_symbolizer,
               data,
               level='debug',
               build_id_dirs=(),
               ids_txt=None,
               symbolizer_output=None,
               parent_step=None):
    """Invokes zircon's symbolization script to symbolize the given data.

    Args:
      symbolize_tool (Path): The path to the symbolize tool.
      llvm_symbolizer (Path): The path to the llvm_symbolizer tool.
      data (String): Step output.
      level (String): Debug level passed to the symbolize tool.
      build_id_dirs (seq(Path)): A list of build-id directories.
      ids_txt (Path|None): The path to the ids.txt file, which maps ELF
        build-ids, to file paths.
      ids_txt: Ids of the build artifacts.
      symbolizer_output: A string with the path to save the symbolizer output to.
      parent_step (StepData|None): The step to add the symbolized logs to.

    Returns:
      Symbolizer output, split into lines.
    """
    assert build_id_dirs or ids_txt,\
        'one of ids.txt or a build-id directory must be supplied'

    parent_step = parent_step or self.m.step.active_result
    symbolize_cmd = [
        symbolize_tool,
    ]

    if level:
      symbolize_cmd.extend(['-level', level])
    if ids_txt:
      symbolize_cmd.extend(['-ids', ids_txt])

    # Disable coverage for the following block. Once the ids.txt-to-build-id
    # migration is complete, we will get coverage for free.
    for build_id_dir in build_id_dirs:  # pragma: no cover
      symbolize_cmd.extend(['-build-id-dir', build_id_dir])

    symbolize_cmd.extend(['-llvm-symbolizer', llvm_symbolizer])
    symbolize_cmd.extend(
        ['-json-output',
         self.m.json.output(name=self._OUTPUT_JSON)])

    symbolize_result = self.m.step(
        'symbolize logs',
        symbolize_cmd,
        stdin=self.m.raw_io.input(data=data),
        stdout=self.m.raw_io.output(
            leak_to=symbolizer_output, name=self.LOG),
        step_test_data=lambda: (
          self.m.raw_io.test_api.stream_output('blah\nblah\n')
          + self.m.json.test_api.output({}, name=self._OUTPUT_JSON)
        ),
        infra_step=True)  # yapf: disable

    symbolized_lines = symbolize_result.stdout.splitlines()
    if symbolized_lines:
      parent_step.presentation.logs['symbolized logs'] = symbolized_lines

    return symbolized_lines
