(comment) @comment
(string) @string
(number) @number
(clock) @number
(operator) @operator
(stop) @punctuation.delimiter
(comma) @punctuation.delimiter
["(" ")"] @punctuation.bracket
((word) @keyword (#match? @keyword "(?i)^(set|say|if|otherwise|repeat|while|until|to|for|return|use)$"))
((word) @constant.builtin (#match? @constant.builtin "(?i)^(true|false|yes|no|nothing)$"))
