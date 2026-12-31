# Check the exit status (including the byte comparison) as well as the
# negotiated mode. CTest's PASS_REGULAR_EXPRESSION alone ignores the exit code.
execute_process(
    COMMAND "${PAIR}" "${ROM}" "${DSP}" - 50 2000 - "${SETUP}" "${ANSWER_SETUP}" "${LOSS}"
    RESULT_VARIABLE status OUTPUT_VARIABLE trace ERROR_VARIABLE errors)
message("${trace}${errors}")
foreach(side "caller  " "answerer")
    string(FIND "${trace}" "${side}: CONNECT ${CARRIER}\n" connection)
    if(NOT "${status}" STREQUAL "0" OR connection EQUAL -1)
        message(FATAL_ERROR "Expected ${CARRIER} and byte-exact data from ${side} (exit ${status})")
    endif()
endforeach()
