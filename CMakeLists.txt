cmake_minimum_required(VERSION 3.16)
project(rm_wireless_rtt_studio LANGUAGES C)
set(CMAKE_C_STANDARD 99)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF)
if(CMAKE_C_COMPILER_ID MATCHES "GNU|Clang")
    add_compile_options(-std=c99 -pedantic-errors -Wall -Wextra)
endif()
set(RM_RTT_SOURCES
    mcu_sdk/src/core/rm_rtt_core.c
    mcu_sdk/src/core/rm_rtt_frame.c
    mcu_sdk/src/core/rm_rtt_param.c
    mcu_sdk/src/io/rm_rtt_bootbuf.c
    mcu_sdk/src/io/rm_rtt_segger_io.c
)
add_library(rm_rtt STATIC ${RM_RTT_SOURCES})
target_include_directories(rm_rtt PUBLIC mcu_sdk/include)
if(UNIX)
    target_link_libraries(rm_rtt PUBLIC m)
endif()
include(CTest)
if(BUILD_TESTING)
    foreach(case frame_cobs param_safety boot_sequence)
        add_executable(test_${case} mcu_sdk/test/test_${case}.c)
        target_link_libraries(test_${case} PRIVATE rm_rtt)
        if(CMAKE_C_COMPILER_ID MATCHES "GNU|Clang")
            target_compile_options(test_${case} PRIVATE -UNDEBUG)
        endif()
        add_test(NAME ${case} COMMAND test_${case})
    endforeach()
endif()
