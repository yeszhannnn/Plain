//! Import-free calendar arithmetic. The native and reference implementations
//! use the same civil-day algorithm and ISO validation. Named zones are a
//! pinned, deliberately bounded IANA transition snapshot, not the host clock.
use super::{digits, is_moment, month_days};
#[path = "offline_zones.rs"]
mod zones;
const UNITS: [i64;5] = [1,60,3600,86400,604800];
const MONTHS: [&str;12] = ["January","February","March","April","May","June","July","August","September","October","November","December"];
const WEEKDAYS: [&str;7] = ["Sunday","Monday","Tuesday","Wednesday","Thursday","Friday","Saturday"];
const TOKENS: [&str;8] = ["YYYY","Month","Weekday","MM","DD","hh","mm","ss"];
const LIMIT: usize = 4096;

#[derive(Debug)]
pub enum Failure { Date(String), Unsupported }
type R<T> = Result<T,Failure>;
fn date_error(message: &str) -> Failure { Failure::Date(message.into()) }
fn range_error() -> Failure { date_error("The date is outside the years 1 to 9999.") }
fn bounded(s:&str)->R<()> {
    if s.len()>LIMIT || s.contains('\0') { Err(Failure::Unsupported) } else { Ok(()) }
}
fn days(y:i64,m:i64,d:i64)->i64 {
    let y=y-i64::from(m<=2);
    let era=y.div_euclid(400);
    let yoe=y-era*400;
    let doy=(153*(m+if m>2 {-3} else {9})+2)/5+d-1;
    era*146097+yoe*365+yoe/4-yoe/100+doy-719468
}
fn civil(z:i64)->(i64,i64,i64) {
    let z=z+719468;
    let era=z.div_euclid(146097);
    let doe=z-era*146097;
    let yoe=(doe-doe/1460+doe/36524-doe/146096)/365;
    let doy=doe-(365*yoe+yoe/4-yoe/100);
    let mp=(5*doy+2)/153;
    let d=doy-(153*mp+2)/5+1;
    let m=mp+if mp<10 {3} else {-9};
    (yoe+era*400+i64::from(m<=2),m,d)
}
#[derive(Default)]
struct Moment { y:i64,m:i64,d:i64,h:i64,mi:i64,s:i64,time:bool,zone:bool,off:i64 }
impl Moment {
    fn wall(&self)->i64 { days(self.y,self.m,self.d)*86400+self.h*3600+self.mi*60+self.s }
    fn set_wall(&mut self,w:i64)->R<()> {
        let z=w.div_euclid(86400);
        if z<days(1,1,1) || z>days(9999,12,31) {return Err(range_error());}
        (self.y,self.m,self.d)=civil(z);
        let s=w.rem_euclid(86400);
        (self.h,self.mi,self.s)=(s/3600,s/60%60,s%60);
        Ok(())
    }
    fn valid(&self)->bool {
        (1..=9999).contains(&self.y)&&(1..=12).contains(&self.m)
            &&(1..=month_days(self.y,self.m)).contains(&self.d)&&(0..=23).contains(&self.h)
            &&(0..=59).contains(&self.mi)&&(0..=59).contains(&self.s)
    }
    fn show(&self)->String {
        let mut s=format!("{:04}-{:02}-{:02}",self.y,self.m,self.d);
        if self.time {s.push_str(&format!("T{:02}:{:02}:{:02}",self.h,self.mi,self.s));}
        if self.zone {
            if self.off==0 {s.push('Z');}
            else {
                let a=self.off.abs();
                s.push_str(&format!("{}{:02}:{:02}",if self.off<0 {"-"} else {"+"},a/3600,a/60%60));
            }
        }
        s
    }
}
fn parse(text:&str)->R<Moment> {
    bounded(text)?;
    if !is_moment(text) {
        return Err(Failure::Date(format!("The date \"{text}\" is not understood. Write it like 2026-12-01 or 2026-12-01T10:30:00.")));
    }
    let s=text.as_bytes();
    let at=|i,n|digits(s,i,n).ok_or(Failure::Unsupported);
    let mut t=Moment{y:at(0,4)?,m:at(5,2)?,d:at(8,2)?,..Moment::default()};
    if s.len()>10 {
        t.time=true; t.h=at(11,2)?; t.mi=at(14,2)?;
        let mut pos=16;
        if s.get(pos)==Some(&b':') {t.s=at(pos+1,2)?;pos+=3;}
        if let Some(ch)=s.get(pos) {
            t.zone=true;
            if *ch!=b'Z' {t.off=(if *ch==b'-' {-1} else {1})*(at(pos+1,2)?*3600+at(pos+4,2)?*60);}
        }
    }
    Ok(t)
}
pub fn add(text:&str,mut n:i64,unit:usize,before:bool)->R<String> {
    let mut t=parse(text)?;
    if !(-1_000_000_000_000..=1_000_000_000_000).contains(&n) {return Err(range_error());}
    if before {n=-n;}
    if unit>=5 {
        if !(-1_000_000..=1_000_000).contains(&n) {return Err(range_error());}
        let total=t.y*12+t.m-1+n*if unit==6 {12} else {1};
        t.y=total.div_euclid(12);t.m=total.rem_euclid(12)+1;
        if !(1..=9999).contains(&t.y) {return Err(range_error());}
        t.d=t.d.min(month_days(t.y,t.m));
    } else {
        if unit<=2 {t.time=true;}
        t.set_wall(t.wall()+n*UNITS[unit])?;
    }
    Ok(t.show())
}
pub fn between(a:&str,b:&str,unit:usize)->R<i64> {
    let (x,y)=(parse(a)?,parse(b)?);
    if x.zone!=y.zone {return Err(Failure::Date(format!("\"{a}\" and \"{b}\" can't be compared: only one of them has a time zone.")));}
    let (mut ax,mut by)=(x.wall()-x.off,y.wall()-y.off);
    if unit<=4 {return Ok((by-ax)/UNITS[unit]);}
    let sign=if by<ax {std::mem::swap(&mut ax,&mut by);-1} else {1};
    let (mut p,mut q)=(Moment::default(),Moment::default());
    p.set_wall(ax)?;q.set_wall(by)?;
    let mut months=(q.y*12+q.m)-(p.y*12+p.m);
    if q.d*86400+q.h*3600+q.mi*60+q.s<p.d*86400+p.h*3600+p.mi*60+p.s {months-=1;}
    Ok(sign*if unit==6 {months/12} else {months})
}
fn offset(name:&str,t:i64)->R<i64> {
    if name=="UTC" || name=="Z" {return Ok(0);}
    let s=name.as_bytes();
    if s.len()==6 && matches!(s[0],b'+'|b'-') {
        if let (Some(h),Some(m))=(digits(s,1,2),digits(s,4,2)) {
            if s[3]==b':'&&h<=23&&m<=59 {return Ok((if s[0]==b'-' {-1} else {1})*(h*3600+m*60));}
        }
        return Err(Failure::Date(format!("I don't know the time zone \"{name}\".")));
    }
    let rows=zones::transitions(name).ok_or(Failure::Unsupported)?;
    if !(zones::FIRST..zones::END).contains(&t) {return Err(Failure::Unsupported);}
    let pos=rows.partition_point(|(start,_)|*start<=t);
    Ok(rows.get(pos.checked_sub(1).ok_or(Failure::Unsupported)?).ok_or(Failure::Unsupported)?.1)
}
pub fn in_zone(text:&str,name:&str)->R<String> {
    bounded(name)?;
    let t=parse(text)?;
    let w=t.wall();
    let utc=if t.zone {w-t.off} else { w-offset(name,w-offset(name,w)?)? };
    let off=offset(name,utc)?;
    let mut r=Moment{time:true,zone:true,off,..Moment::default()};
    r.set_wall(utc+off)?;Ok(r.show())
}
fn token_at(s:&[u8])->Option<usize> {
    TOKENS.iter().position(|t| s.starts_with(t.as_bytes()))
}
pub fn format(text:&str,f:&str)->R<String> {
    bounded(f)?;
    let t=parse(text)?;
    let mut out=String::new();let mut i=0;
    while i<f.len() {
        if let Some(k)=token_at(&f.as_bytes()[i..]) {
            let v=[t.y,0,0,t.m,t.d,t.h,t.mi,t.s][k];
            i+=TOKENS[k].len();
            match k {
                1=>out.push_str(MONTHS[(t.m-1) as usize]),
                2=>out.push_str(WEEKDAYS[(days(t.y,t.m,t.d)+4).rem_euclid(7) as usize]),
                0=>out.push_str(&format!("{v:04}")),
                _=>out.push_str(&format!("{v:02}")),
            }
        } else {
            let ch=f[i..].chars().next().ok_or(Failure::Unsupported)?;
            i+=ch.len_utf8();out.push(ch);
        }
    }
    Ok(out)
}
pub fn read(text:&str,f:&str)->R<String> {
    bounded(text)?;bounded(f)?;
    let bad=||Failure::Date(format!("\"{text}\" is not a date written as \"{f}\"."));
    let (s,f)=(text.as_bytes(),f.as_bytes());
    let (mut i,mut j)=(0,0);let mut seen=[false;8];let mut t=Moment::default();
    while j<f.len() {
        if let Some(k)=token_at(&f[j..]) {
            j+=TOKENS[k].len();seen[k]=true;
            if k==1||k==2 {
                let names:&[&str]=if k==1{&MONTHS}else{&WEEKDAYS};
                let (idx,name)=names.iter().enumerate().find(|(_,name)|
                    s.get(i..i+name.len()).is_some_and(|got|got.eq_ignore_ascii_case(name.as_bytes()))).ok_or_else(bad)?;
                i+=name.len();if k==1{t.m=idx as i64+1;}continue;
            }
            let max=if k==0 {4} else {2};let (mut n,mut count)=(0,0);
            while count<max {
                if let Some(b)=s.get(i).filter(|x|x.is_ascii_digit()) {n=n*10+i64::from(*b-b'0');count+=1;i+=1;}
                else {break;}
            }
            if count<if k==0 {4} else {1} {return Err(bad());}
            match k {0=>t.y=n,3=>t.m=n,4=>t.d=n,5=>t.h=n,6=>t.mi=n,7=>t.s=n,_=>return Err(bad())}
        } else {
            if s.get(i)!=f.get(j) {return Err(bad());}
            i+=1;j+=1;
        }
    }
    if i!=s.len()||!seen[0]||!(seen[1]||seen[3])||!seen[4]||!t.valid(){return Err(bad());}
    t.time=seen[5]||seen[6]||seen[7];
    Ok(t.show())
}
