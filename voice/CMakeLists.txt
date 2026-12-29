# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
cmake_minimum_required(VERSION 3.22)
project(hfinterop_freedv_voice C CXX)
set(CMAKE_CXX_STANDARD 20)
add_subdirectory(${FREEDV_BACKEND_DIR} freedv-backend EXCLUDE_FROM_ALL)
add_executable(freedv_voice freedv_voice.cpp)
target_link_libraries(freedv_voice PRIVATE fdv_audio_pipeline)
set_target_properties(freedv_voice PROPERTIES BUILD_RPATH "${RADE_C_BINARY_DIR}/src")
