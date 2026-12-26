//! Ordered Thompson matching for the offline preview. No captures and no
//! external code. Validate with the existing grammar before interpreting it.
//! Deliberately refuse nullable repeated bodies and resource-heavy programs.
use super::{escaped, pattern_problem};
use std::collections::HashSet;

const MAX_PATTERN: usize = 256;
const MAX_TEXT: usize = 4096;
const MAX_CODE: usize = 1024;
const MAX_STEPS: usize = 100_000;
const MAX_STATES: usize = 32_768;
const MAX_OUTPUT: usize = 65_536;

#[derive(Debug, PartialEq)]
pub enum Failure { Invalid(&'static str), Limit }

type R<T> = Result<T, Failure>;
type Ranges = Vec<(u32, u32)>;

#[derive(Clone)]
enum Atom {
    Char(u32), Any, Class(bool, Ranges), Begin, End,
    Seq(Vec<Atom>), Alt(Vec<Atom>),
    Repeat(Box<Atom>, usize, Option<usize>, bool),
}
impl Atom {
    fn nullable(&self) -> bool {
        match self {
            Atom::Char(_) | Atom::Any | Atom::Class(..) => false,
            Atom::Begin | Atom::End => true,
            Atom::Seq(xs) => xs.iter().all(Atom::nullable),
            Atom::Alt(xs) => xs.iter().any(Atom::nullable),
            Atom::Repeat(a, lo, _, _) => *lo == 0 || a.nullable(),
        }
    }
}
fn shorthand(c: u32) -> Option<Ranges> {
    Some(match char::from_u32(c)?.to_ascii_lowercase() {
        'd' => vec![(48,57)],
        'w' => vec![(48,57),(65,90),(97,122),(95,95)],
        's' => vec![(32,32),(9,13)],
        _ => return None,
    })
}
struct Parser { p: Vec<u32>, i: usize }
impl Parser {
    fn peek(&self) -> Option<char> { self.p.get(self.i).and_then(|c| char::from_u32(*c)) }
    fn take(&mut self) -> R<u32> { let c = *self.p.get(self.i).ok_or(Failure::Limit)?; self.i += 1; Ok(c) }
    fn at(&mut self, ch: char) -> bool { if self.peek() == Some(ch) {self.i+=1; true} else {false} }
    fn expect(&mut self, ch: char) -> R<()> { if self.at(ch) {Ok(())} else {Err(Failure::Limit)} }
    fn number(&mut self) -> R<usize> {
        let mut n = 0usize;
        let begin = self.i;
        while let Some(c) = self.peek().filter(char::is_ascii_digit) {
            self.i += 1;
            n = n.checked_mul(10).and_then(|x| x.checked_add(c as usize - 48)).ok_or(Failure::Limit)?;
            if n > 1000 {return Err(Failure::Limit);}
        }
        if self.i == begin { return Err(Failure::Limit); }
        Ok(n)
    }
    fn class(&mut self) -> R<Atom> {
        let neg = self.at('^');
        let mut first = true;
        let mut ranges = Vec::new();
        while first || self.peek() != Some(']') {
            first = false;
            let mut low = self.take()?;
            if low == 92 {
                let e = self.take()?;
                // Existing validator excludes uppercase shorthand inside classes.
                if let Some(r) = shorthand(e) { ranges.extend(r); continue; }
                low = escaped(e);
            }
            let mut high = low;
            if self.peek() == Some('-') && self.p.get(self.i+1).is_some_and(|c| *c != 93) {
                self.i += 1;
                high = self.take()?;
                if high == 92 { high = escaped(self.take()?); }
            }
            ranges.push((low, high));
        }
        self.expect(']')?;
        Ok(Atom::Class(neg, ranges))
    }
    fn atom(&mut self) -> R<Atom> {
        let c = self.take()?;
        Ok(match char::from_u32(c).ok_or(Failure::Limit)? {
            '(' => {
                if self.at('?') { self.expect(':')?; }
                let a = self.alt()?;
                self.expect(')')?;
                a
            }
            '[' => self.class()?,
            '.' => Atom::Any,
            '^' => Atom::Begin,
            '$' => Atom::End,
            '\\' => {
                let e = self.take()?;
                if let Some(r) = shorthand(e) { Atom::Class(e < 97, r) } else { Atom::Char(escaped(e)) }
            }
            _ => Atom::Char(c),
        })
    }
    fn seq(&mut self) -> R<Atom> {
        let mut xs = Vec::new();
        while !matches!(self.peek(), None | Some('|' | ')')) {
            let mut a = self.atom()?;
            let repeat = match self.peek() {
                Some('*') => {self.i+=1; Some((0,None))},
                Some('+') => {self.i+=1; Some((1,None))},
                Some('?') => {self.i+=1; Some((0,Some(1)))},
                Some('{') => {
                    self.i+=1;
                    let lo=self.number()?;
                    let hi=if self.at(',') {
                        if self.peek()==Some('}') { None } else {Some(self.number()?)}
                    } else {Some(lo)};
                    self.expect('}')?;
                    Some((lo,hi))
                }
                _ => None,
            };
            if let Some((lo,hi)) = repeat {
                let lazy = self.at('?');
                if a.nullable() { return Err(Failure::Limit); }
                a = Atom::Repeat(Box::new(a),lo,hi,lazy);
            }
            xs.push(a);
        }
        Ok(Atom::Seq(xs))
    }
    fn alt(&mut self) -> R<Atom> {
        let mut xs = vec![self.seq()?];
        while self.at('|') { xs.push(self.seq()?); }
        Ok(Atom::Alt(xs))
    }
}

// Continuation-based program construction: compile the tail first, so every
// instruction has a concrete successor, even in nested repeated/alternate
// groups. SPLIT order preserves native first-alternative and greedy/lazy rules.
enum Ins { Char(u32,usize), Any(usize), Class(bool,Ranges,usize), Begin(usize), End(usize), Split(usize,usize), Match }
struct Machine { ins: Vec<Ins>, entry: usize }
impl Machine {
    fn emit(&mut self, ins: Ins) -> R<usize> {
        if self.ins.len() >= MAX_CODE { return Err(Failure::Limit); }
        let id = self.ins.len(); self.ins.push(ins); Ok(id)
    }
    fn compile(&mut self, a: &Atom, next: usize) -> R<usize> {
        match a {
            Atom::Char(c) => self.emit(Ins::Char(*c,next)),
            Atom::Any => self.emit(Ins::Any(next)),
            Atom::Class(n,r) => self.emit(Ins::Class(*n,r.clone(),next)),
            Atom::Begin => self.emit(Ins::Begin(next)),
            Atom::End => self.emit(Ins::End(next)),
            Atom::Seq(xs) => xs.iter().rev().try_fold(next, |at,x| self.compile(x,at)),
            Atom::Alt(xs) => {
                let mut choices = xs.iter().rev();
                let mut tail = self.compile(choices.next().ok_or(Failure::Limit)?,next)?;
                for x in choices {
                    let head=self.compile(x,next)?;
                    tail=self.emit(Ins::Split(head,tail))?;
                }
                Ok(tail)
            }
            Atom::Repeat(x,lo,hi,lazy) => {
                let mut tail=next;
                if let Some(hi)=hi {
                    for _ in *lo..*hi {
                        let head=self.compile(x,tail)?;
                        // Native exits directly from each optional repetition.
                        tail=self.emit(if *lazy {Ins::Split(next,head)} else {Ins::Split(head,next)})?;
                    }
                } else {
                    let split=self.emit(Ins::Match)?;
                    let head=self.compile(x,split)?;
                    self.ins[split]=if *lazy {Ins::Split(next,head)} else {Ins::Split(head,next)};
                    tail=split;
                }
                for _ in 0..*lo {tail=self.compile(x,tail)?;}
                Ok(tail)
            }
        }
    }

    fn new(source: &str, whole: bool) -> R<Self> {
        if source.len() > MAX_PATTERN || source.contains('\0') { return Err(Failure::Limit); }
        if let Some(why)=pattern_problem(source,whole) { return Err(Failure::Invalid(why)); }
        let mut parser=Parser {p:source.chars().map(|c|c as u32).collect(),i:0};
        let a=parser.alt()?;
        if parser.i != parser.p.len() {return Err(Failure::Limit);}
        let mut m=Machine { ins:vec![Ins::Match],entry:0 };
        let tail=if whole {m.emit(Ins::End(0))?} else {0};
        m.entry=m.compile(&a,tail)?;
        Ok(m)
    }

    fn at(&self,t:&[u32], start:usize, steps:&mut usize) -> R<Option<usize>> {
        let mut stack=vec![(self.entry,start)];
        let mut seen=HashSet::new();
        while let Some((pc,p))=stack.pop() {
            *steps=steps.checked_add(1).ok_or(Failure::Limit)?;
            if *steps > MAX_STEPS || seen.len() >= MAX_STATES { return Err(Failure::Limit); }
            if !seen.insert((pc,p)) {continue;}
            match self.ins.get(pc).ok_or(Failure::Limit)? {
                Ins::Match => return Ok(Some(p)),
                Ins::Char(c,next) if t.get(p)==Some(c) => stack.push((*next,p+1)),
                Ins::Any(next) if t.get(p).is_some_and(|x|*x!=10) => stack.push((*next,p+1)),
                Ins::Class(neg,r,next) if t.get(p).is_some_and(|ch| r.iter().any(|(lo,hi)|lo<=ch && ch<=hi)!=*neg) => stack.push((*next,p+1)),
                Ins::Begin(next) if p==0 => stack.push((*next,p)),
                Ins::End(next) if p==t.len() => stack.push((*next,p)),
                Ins::Split(a,b) => { stack.push((*b,p)); stack.push((*a,p)); }
                _ => {}
            }
        }
        Ok(None)
    }
    fn find(&self,t:&[u32],from:usize,steps:&mut usize)->R<Option<(usize,usize)>> {
        for start in from..=t.len() {
            if let Some(end)=self.at(t,start,steps)? {return Ok(Some((start,end)));}
        }
        Ok(None)
    }
}
fn decode(text:&str)->R<(Vec<u32>,Vec<usize>)> {
    if text.len()>MAX_TEXT || text.contains('\0') {return Err(Failure::Limit);}
    let (mut cp,mut offsets)=(Vec::new(),Vec::new());
    for (idx,ch) in text.char_indices() { cp.push(ch as u32); offsets.push(idx); }
    offsets.push(text.len());
    Ok((cp,offsets))
}
pub fn matches(text:&str,source:&str,whole:bool)->R<bool> {
    let m=Machine::new(source,whole)?;
    let (cp,_)=decode(text)?;
    let mut steps=0;
    if whole {Ok(m.at(&cp,0,&mut steps)?.is_some())}
    else {Ok(m.find(&cp,0,&mut steps)?.is_some())}
}
fn spans(text:&str,source:&str)->R<Vec<(usize,usize)>> {
    let m=Machine::new(source,false)?;
    let (cp,offset)=decode(text)?;
    let mut out=Vec::new(); let mut pos=0; let mut steps=0;
    while let Some((start,end))=m.find(&cp,pos,&mut steps)? {
        if start==end {pos=start+1; continue;}
        out.push((offset[start],offset[end])); pos=end;
    }
    Ok(out)
}
pub fn all(text:&str,source:&str)->R<Vec<String>> {
    Ok(spans(text,source)?.into_iter().map(|(a,b)|text[a..b].to_owned()).collect())
}
pub fn replace(text:&str,source:&str,by:&str)->R<String> {
    if by.len()>MAX_TEXT || by.contains('\0') {return Err(Failure::Limit);}
    let mut out=String::new(); let mut at=0;
    for (a,b) in spans(text,source)? {
        if out.len()+a-at+by.len()>MAX_OUTPUT {return Err(Failure::Limit);}
        out.push_str(&text[at..a]); out.push_str(by); at=b;
    }
    if out.len()+text.len()-at>MAX_OUTPUT {return Err(Failure::Limit);}
    out.push_str(&text[at..]); Ok(out)
}
