# Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
# SPDX-License-Identifier: BSD-3-Clause
cmake_minimum_required(VERSION 3.16)
project(omnilink_lite_sdk VERSION 1.0.11 LANGUAGES CXX)

if(NOT WIN32 AND NOT CMAKE_SYSTEM_NAME STREQUAL "Linux")
    message(FATAL_ERROR "The OMNILINK LITE C++ SDK supports Windows and Linux")
endif()

add_subdirectory(python/native)

find_package(Boost 1.74 CONFIG REQUIRED)
find_package(nlohmann_json 3.10 REQUIRED)
find_package(Threads REQUIRED)
add_library(omnilink_device STATIC cpp/src/sdk.cpp)
add_library(omnilink::device ALIAS omnilink_device)
target_compile_features(omnilink_device PUBLIC cxx_std_17)
target_include_directories(omnilink_device PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}/cpp/include")
target_link_libraries(omnilink_device PUBLIC omnilink::c nlohmann_json::nlohmann_json
                                       PRIVATE Boost::headers Threads::Threads)
if(WIN32)
    target_link_libraries(omnilink_device PRIVATE ws2_32 mswsock)
endif()
set_target_properties(omnilink_device PROPERTIES CXX_EXTENSIONS OFF POSITION_INDEPENDENT_CODE ON)
if(MSVC)
    target_compile_options(omnilink_device PUBLIC /utf-8)
endif()

option(OMNILINK_BUILD_CONTRACT_TESTS "Check Python/C/C++ against a simulated local collector" OFF)
if(OMNILINK_BUILD_CONTRACT_TESTS)
    enable_testing()
    enable_language(C)
    find_package(Python3 REQUIRED COMPONENTS Interpreter)
    add_executable(omnilink-test-c tests/local/reader.c)
    target_link_libraries(omnilink-test-c PRIVATE omnilink::c)
    add_executable(omnilink-test-cpp tests/local/reader.cpp)
    target_link_libraries(omnilink-test-cpp PRIVATE omnilink::device)
    add_test(NAME local-device-contract COMMAND Python3::Interpreter
        "${CMAKE_CURRENT_SOURCE_DIR}/tests/local/contract.py"
        "$<TARGET_FILE:omnilink_c>" "$<TARGET_FILE:omnilink-test-c>" "$<TARGET_FILE:omnilink-test-cpp>")
endif()

set(omnilink_examples_default OFF)
if(CMAKE_CURRENT_SOURCE_DIR STREQUAL CMAKE_SOURCE_DIR)
    set(omnilink_examples_default ON)
endif()
option(OMNILINK_BUILD_EXAMPLES "Build the OMNILINK LITE monitor example" ${omnilink_examples_default})
if(OMNILINK_BUILD_EXAMPLES)
    add_executable(omnilink-monitor-cpp cpp/examples/monitor.cpp)
    target_link_libraries(omnilink-monitor-cpp PRIVATE omnilink::device)
    if(WIN32)
        add_custom_command(TARGET omnilink-monitor-cpp POST_BUILD
            COMMAND "${CMAKE_COMMAND}" -E copy_if_different
                "$<TARGET_FILE:omnilink_c>" "$<TARGET_FILE_DIR:omnilink-monitor-cpp>")
    endif()
endif()
