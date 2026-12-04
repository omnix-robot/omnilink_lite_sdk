cmake_minimum_required(VERSION 3.16)
project(omnilink_c_sdk VERSION 1.0.6 LANGUAGES C)

if(NOT WIN32 AND NOT CMAKE_SYSTEM_NAME STREQUAL "Linux")
    message(FATAL_ERROR "The OmniLink C SDK supports Windows and Linux")
endif()

find_package(Python3 REQUIRED COMPONENTS Interpreter)
set(model_urdf "${CMAKE_CURRENT_SOURCE_DIR}/../web/public/urdf/omnilink_lite.urdf")
set(model_include "${CMAKE_CURRENT_BINARY_DIR}/model.inc")
add_custom_command(
    OUTPUT "${model_include}"
    COMMAND Python3::Interpreter "${CMAKE_CURRENT_SOURCE_DIR}/generate_model.py" "${model_urdf}" "${model_include}"
    DEPENDS "${model_urdf}" generate_model.py
    VERBATIM
)

add_library(omnilink_c SHARED src/client.c src/kinematics.c "${model_include}")
add_library(omnilink::c ALIAS omnilink_c)
set_target_properties(omnilink_c PROPERTIES
    C_STANDARD 11 C_STANDARD_REQUIRED YES C_EXTENSIONS OFF
    C_VISIBILITY_PRESET hidden OUTPUT_NAME omnilink_c
    VERSION "${PROJECT_VERSION}" SOVERSION "${PROJECT_VERSION_MAJOR}")
target_include_directories(omnilink_c PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}/include"
                                      PRIVATE "${CMAKE_CURRENT_BINARY_DIR}")
target_compile_definitions(omnilink_c PRIVATE OMNILINK_BUILD)
if(WIN32)
    target_link_libraries(omnilink_c PRIVATE ws2_32)
else()
    target_link_libraries(omnilink_c PRIVATE m)
endif()

install(TARGETS omnilink_c RUNTIME DESTINATION bin LIBRARY DESTINATION lib ARCHIVE DESTINATION lib)
install(DIRECTORY include/ DESTINATION include)

option(OMNILINK_BUILD_C_EXAMPLE "Build the C monitor example" OFF)
if(OMNILINK_BUILD_C_EXAMPLE)
    add_executable(omnilink-monitor-c examples/monitor.c)
    target_link_libraries(omnilink-monitor-c PRIVATE omnilink::c)
endif()
