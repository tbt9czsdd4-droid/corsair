# Reusable Quartus Prime CLI report extractor (outputs JSON).
# Usage:
#   quartus_sh -t extract_reports.tcl <project_name> <output_json_path>

load_package project
load_package report

if {$argc < 2} {
    post_message -type error "Usage: extract_reports.tcl <project_name> <output_json_path>"
    qexit -error
}

set project_name [lindex $argv 0]
set output_json  [lindex $argv 1]

proc json_escape {str} {
    set out $str
    set out [string map [list "\\" "\\\\" "\"" "\\\"" "\n" "\\n" "\r" "\\r" "\t" "\\t"] $out]
    return "\"$out\""
}

proc dump_panel_json {panel_id} {
    set nrows [get_number_of_rows -id $panel_id]
    set ncols [get_number_of_columns -id $panel_id]
    set row_strs {}
    for {set r 0} {$r < $nrows} {incr r} {
        set col_strs {}
        for {set c 0} {$c < $ncols} {incr c} {
            if {[catch {set val [get_report_panel_data -id $panel_id -row $r -col $c]}]} {
                set val ""
            }
            lappend col_strs [json_escape $val]
        }
        lappend row_strs "\[[join $col_strs ", "]\]"
    }
    return "\[\n      [join $row_strs ",\n      "]\n    \]"
}

proc should_extract_panel {panel_name} {
    set exact_targets [list \
        "Analysis & Synthesis||Analysis & Synthesis Summary" \
        "Analysis & Synthesis||Analysis & Synthesis RAM Summary" \
        "Fitter||Fitter Summary" \
        "Fitter||Resource Section||Fitter RAM Summary" \
    ]
    if {[lsearch -exact $exact_targets $panel_name] >= 0} {
        return 1
    }
    if {[string match "Timing Analyzer||*Setup Summary*" $panel_name]} {
        return 1
    }
    if {[string match "Timing Analyzer||*Hold Summary*" $panel_name]} {
        return 1
    }
    if {[string match "Timing Analyzer||*Minimum Pulse Width Summary*" $panel_name]} {
        return 1
    }
    if {[string match "Timing Analyzer||*Fmax Summary*" $panel_name]} {
        return 1
    }
    return 0
}

project_open $project_name
load_report

set all_panels [get_report_panel_names]
set panel_entries {}

foreach pname $all_panels {
    if {[should_extract_panel $pname]} {
        set pid [get_report_panel_id $pname]
        if {$pid != -1} {
            set pjson [dump_panel_json $pid]
            lappend panel_entries "    [json_escape $pname]: $pjson"
        }
    }
}

unload_report
project_close

set fh [open $output_json w]
puts $fh "{"
puts $fh "  \"project\": [json_escape $project_name],"
puts $fh "  \"panels\": {"
puts $fh [join $panel_entries ",\n"]
puts $fh "  }"
puts $fh "}"
close $fh
