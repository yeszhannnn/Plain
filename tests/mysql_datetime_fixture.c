/* Exercise the actual native DATETIME/TIMESTAMP text normalizer with the
 * official MYSQL_FIELD layout and raw string-format controls, never a server. */
#include "../runtime/mysql_datetime.h"
#include <stdio.h>
#include <stdlib.h>

int main(int argc,char **argv) {
    if (argc!=4) return 2;
    MYSQL_FIELD field={0};
    field.type=(enum enum_field_types)strtoul(argv[1],NULL,10);
    field.decimals=(unsigned)strtoul(argv[2],NULL,10);
    char normalized[27];
    puts(my_datetime_text(&field,argv[3],strlen(argv[3]),normalized));
    return 0;
}
