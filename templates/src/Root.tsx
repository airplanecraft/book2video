import React from 'react';
import {Composition} from 'remotion';
import {Episode, EpisodeData} from './scenes';
// data.json 由 scripts/rsi.py build 从 spec + 音频时长生成，勿手改
import data from './data.json';

export const Root: React.FC = () => (
  <Composition
    id="Episode"
    component={Episode as React.FC<any>}
    defaultProps={{data: data as EpisodeData}}
    durationInFrames={(data as EpisodeData).totalFrames}
    fps={(data as EpisodeData).fps}
    width={1920}
    height={1080}
  />
);
