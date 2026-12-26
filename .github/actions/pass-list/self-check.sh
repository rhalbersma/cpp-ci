#!/usr/bin/env bash
# Builds a small project through the pass list and requires each change to rebuild what it reaches and no more.
set -euo pipefail

list=$PWD/.github/actions/pass-list/pass_list.py
python=$(command -v python3 || command -v python)
mkdir -p project/include
cat > project/CMakeLists.txt <<'EOF'
cmake_minimum_required(VERSION 4.2)
project(listed LANGUAGES CXX)
enable_testing()
set(CMAKE_CXX_SCAN_FOR_MODULES OFF)
include_directories(include)
add_library(helper STATIC helper.cpp)
foreach(name one two)
    add_executable(${name} ${name}.cpp)
    target_link_libraries(${name} PRIVATE helper)
    add_test(NAME ${name} COMMAND ${name})
endforeach()
add_executable(alone alone.cpp)
# Told where the sources are, so it is never skipped; and one run through another program.
add_executable(reader alone.cpp)
target_compile_definitions(reader PRIVATE DATA="${CMAKE_CURRENT_SOURCE_DIR}")
add_test(NAME reader COMMAND reader)
add_executable(emulated alone.cpp)
add_test(NAME emulated COMMAND ${CMAKE_COMMAND} -E env $<TARGET_FILE:emulated>)
add_executable(scripted alone.cpp)
# One that must not compile, which a plain build leaves alone.
file(WRITE ${CMAKE_CURRENT_BINARY_DIR}/refused.cpp "#error refused\n")
add_executable(refused EXCLUDE_FROM_ALL ${CMAKE_CURRENT_BINARY_DIR}/refused.cpp)
add_test(NAME refused COMMAND ${CMAKE_COMMAND} --build ${CMAKE_BINARY_DIR} --config Debug --target refused)
set_tests_properties(refused PROPERTIES WILL_FAIL TRUE)
add_test(NAME scripted COMMAND ${CMAKE_COMMAND} -Dprogram=$<TARGET_FILE:scripted> -P ${CMAKE_CURRENT_SOURCE_DIR}/run.cmake)
EOF
echo 'inline int shared() { return 0; }' > project/include/shared.hpp
echo 'int helper() { return 0; }' > project/helper.cpp
printf '#include <vector>\n#include <shared.hpp>\nint helper();\nint main() { return shared() + helper(); }\n' | tee project/one.cpp > project/two.cpp
echo 'int main() {}' > project/alone.cpp
echo 'execute_process(COMMAND ${program} COMMAND_ERROR_IS_FATAL ANY)' > project/run.cmake
git -C project init -q

# leg <skipped> <succeeds>: a job from an empty build tree, which must skip that many programs.
leg() {
  rm -rf build
  # shellcheck disable=SC2086 # several arguments in one variable
  cmake -S project -B build $CONFIGURE > configure.log || { cat configure.log; exit 1; }
  "$python" "$list" select build store.json | tee select.log
  local result=yes
  "$python" "$list" build build --parallel > build.log 2>&1 || { cat build.log; exit 1; }
  "$python" "$list" test build --output-on-failure > test.log 2>&1 || result=no
  "$python" "$list" record build store.json
  grep -q "notice::$1 of 5 programs" select.log || { echo "::error::expected $1 skipped"; exit 1; }
  [ "$result" = "$2" ] || { cat test.log; echo "::error::expected success: $2"; exit 1; }
}

echo "== first run";            leg 0 yes
echo "== nothing changed";      leg 5 yes; grep -q "; 1 left to build" select.log
echo "== one test edited";      echo '// edited' >> project/one.cpp;             leg 4 yes
echo "== shared header edited"; echo '// edited' >> project/include/shared.hpp;  leg 3 yes
echo "== library edited";       echo '// edited' >> project/helper.cpp;          leg 3 yes
echo "== a test's script edited"; echo '# edited' >> project/run.cmake;     leg 4 yes
echo "== a failing test";       sed 's/return shared()/return 1 + shared()/' project/one.cpp > failing.cpp; mv failing.cpp project/one.cpp; leg 4 no
echo "== still failing";        leg 4 no
echo "== a new header";         touch project/include/vector.hpp;                leg 0 no
echo "== a sanitizer option";  UBSAN_OPTIONS=halt_on_error=1 leg 0 no
