import test from 'node:test';
import assert from 'node:assert/strict';
import {coordinateDegrees, dateLabel, nextFrameIndex, coordinateLink} from '../frontend/assets/controls.js';

test('decimal degree inputs are preserved',()=>assert.deepEqual(coordinateDegrees('150.1','+2.2'),{ra:150.1,dec:2.2}));
test('NASA WISE coordinates parse',()=>{const q=coordinateDegrees('08h55m10.831s','-7d14m42.53s');assert.ok(Math.abs(q.ra-133.79512916666667)<1e-8);assert.ok(Math.abs(q.dec+7.245147222222222)<1e-8);});
test('colon sexagesimal RA is hours',()=>assert.deepEqual(coordinateDegrees('10:00:00','-01:30:00'),{ra:150,dec:-1.5}));
for(const [ra,dec] of [['','0'],['360','0'],['-1','0'],['0','91'],['NaN','0'],['1:99:00','0'],['Infinity','0']])test(`reject invalid ${ra}/${dec}`,()=>assert.throws(()=>coordinateDegrees(ra,dec)));
test('next frame stops without loop',()=>assert.equal(nextFrameIndex(2,3,1,false),null));
test('next frame loops',()=>assert.equal(nextFrameIndex(2,3,1,true),0));
test('previous loops',()=>assert.equal(nextFrameIndex(0,3,-1,true),2));
test('zero frames cannot step',()=>assert.equal(nextFrameIndex(0,0,1,true),null));
test('dates are UTC observation times',()=>assert.equal(dateLabel('2026-05-01T01:02:03Z'),'2026-05-01 01:02:03 UTC'));
test('coordinate links retain wavelength, FOV and embedding',()=>{const u=new URL(coordinateLink('https://example.test',{ra:150,dec:-2,fov_arcmin:6,detector:2,channel:9,release:'current',mode:'channel'},true));assert.equal(u.searchParams.get('ra'),'150');assert.equal(u.searchParams.get('channel'),'9');assert.equal(u.searchParams.get('embed'),'1');});
