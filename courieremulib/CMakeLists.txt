cmake_minimum_required(VERSION 3.16)
project(courieremulib CXX)

if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
    set(CMAKE_BUILD_TYPE Release)
endif()

add_library(courieremulib STATIC src/courier.cpp src/settings.cpp ../native/c5x_core.cpp)
target_include_directories(courieremulib PUBLIC include PRIVATE ../native)
target_compile_features(courieremulib PUBLIC cxx_std_17)

add_executable(courier_at tools/courier_at.cpp)
target_link_libraries(courier_at courieremulib)
add_executable(courier_dial tools/courier_dial.cpp)
target_link_libraries(courier_dial courieremulib)
find_package(Threads REQUIRED)
add_executable(courier_pair tools/courier_pair.cpp)
target_link_libraries(courier_pair courieremulib Threads::Threads)

# The firmware is not ours to ship, so the tests need to be told where it is.
set(COURIER_ROM "" CACHE FILEPATH "A 512 KiB Courier 403 ROM to test with")
set(COURIER_DSP_ROM "" CACHE FILEPATH "The signal processor's 16 KiB internal ROM")
if(COURIER_ROM)
    enable_testing()
    add_executable(courier_test tests/courier_test.cpp)
    target_link_libraries(courier_test courieremulib)
    add_test(NAME commands COMMAND courier_test ${COURIER_ROM})
    if(COURIER_DSP_ROM)
        set(roms ${COURIER_ROM} ${COURIER_DSP_ROM} -)
        add_test(NAME dial COMMAND courier_dial ${roms} ATDT5551234 9 dial busy)
        set_tests_properties(dial PROPERTIES PASS_REGULAR_EXPRESSION
            "heard 5.*heard 5.*heard 5.*heard 1.*heard 2.*heard 3.*heard 4.*modem: BUSY")
        add_test(NAME answer COMMAND courier_dial ${roms} ATS0=2 9 answer incoming)
        set_tests_properties(answer PROPERTIES PASS_REGULAR_EXPRESSION "RING.*RING.*off hook")
        # These pass only if every byte arrives, both ways.
        add_test(NAME call COMMAND courier_pair ${roms} 60 5000 -)
        add_test(NAME call-plain COMMAND courier_pair ${roms} 60 5000 - AT&M0 AT&M0)
    endif()
endif()
