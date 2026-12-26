/* Canonicalize valid MySQL DATETIME/TIMESTAMP text to the reference preview's
 * datetime representation. libmysqlclient uses MYSQL_FIELD.decimals when
 * formatting a temporal value as MYSQL_TYPE_STRING; Connector/Python's
 * decoded datetime has microseconds but its description drops column scale. */
#ifndef PL_MYSQL_DATETIME_H
#define PL_MYSQL_DATETIME_H
#include <mysql/mysql.h>
#include <stddef.h>
#include <string.h>

static inline int my_datetime_digits(const char *p,unsigned n) {
    int value=0;
    for (unsigned i=0;i<n;i++) {
        if (p[i]<'0' || p[i]>'9') return -1;
        value=value*10+(p[i]-'0');
    }
    return value;
}

/* Only valid six-component date/time values of the declared precision.
 * Unrecognized formats, zero/invalid dates, TIME, DATE, numbers and ordinary
 * strings keep their existing representation. This is not validation of
 * arbitrary server values or normalization of time zones. */
static inline const char *my_datetime_text(const MYSQL_FIELD *field,const char *text,size_t len,char normalized[27]) {
    unsigned dec=field->decimals;
    if ((field->type!=MYSQL_TYPE_DATETIME && field->type!=MYSQL_TYPE_TIMESTAMP) ||
        !dec || dec>6 || len!=20+dec ||
        text[4]!='-' || text[7]!='-' || text[10]!=' ' || text[13]!=':' || text[16]!=':' || text[19]!='.')
        return text;
    int year=my_datetime_digits(text,4), month=my_datetime_digits(text+5,2), day=my_datetime_digits(text+8,2);
    int hour=my_datetime_digits(text+11,2), minute=my_datetime_digits(text+14,2), second=my_datetime_digits(text+17,2);
    int fraction=my_datetime_digits(text+20,dec);
    if (year<1 || month<1 || month>12 || day<1 || hour<0 || hour>23 ||
        minute<0 || minute>59 || second<0 || second>59 || fraction<0)
        return text;
    const int days[]={31,28,31,30,31,30,31,31,30,31,30,31};
    int leap=(year%4==0 && (year%100!=0 || year%400==0));
    if (day>days[month-1]+(month==2 && leap)) return text;
    if (!fraction) {
        memcpy(normalized,text,19);
        normalized[19]=0;
    } else {
        memcpy(normalized,text,len);
        memset(normalized+len,'0',26-len);
        normalized[26]=0;
    }
    return normalized;
}
#endif
